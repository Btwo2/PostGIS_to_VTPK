#!/usr/bin/env python3
import os
import re
import sys
import json
import time
import shapely
import zipfile
import argparse
import geopandas as gpd
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()

# PostgreSQL
try:
    PG_HOST = os.getenv("PG_HOST")
    PG_PORT = os.getenv("PG_PORT")
    PG_USER = os.getenv("PG_USER")
    PG_PASS = os.getenv("PG_PASS")
    PG_DB   = os.getenv("PG_DB")
except Exception as e:
    print(f"[ERRO] Erro ao ler variáveis de ambiente do PostgreSQL: {e}")

try:
    # ArcGIS Online
    PORTAL_URL = os.getenv("PORTAL_URL")
    ENTERPRISE_USER = os.getenv("ENTERPRISE_USER")
    ENTERPRISE_PASS = os.getenv("ENTERPRISE_PASS")
except Exception as e:
    print(f"[ERRO] Erro ao ler variáveis de ambiente do ArcGIS: {e}")

# Configurações de diretórios e projeto
OUTPUT_DIR = os.path.join(Path(__file__).parent.resolve(), "output")
HIERARCHY_FILE = os.path.join(OUTPUT_DIR, "hierarchy.json")

os.makedirs(OUTPUT_DIR, exist_ok=True)

def _ler_json(aprx_zip, caminho):
    try:
        return json.loads(aprx_zip.read(caminho).decode("utf-8-sig", errors="ignore"))
    except Exception:
        return None

def extrair_relacoes_e_fontes(aprx_path: str, map_name: str):
    camadas_publicaveis = []

    with zipfile.ZipFile(aprx_path, "r") as aprx_zip:
        nomes_zip = {n.lower(): n for n in aprx_zip.namelist()}

        mapa = None
        for caminho in aprx_zip.namelist():
            if not caminho.endswith(".json"):
                continue
            dados = _ler_json(aprx_zip, caminho)
            if dados and dados.get("type") == "CIMMap" and dados.get("name") == map_name:
                mapa = dados
                print(f"[INFO] Mapa '{map_name}' encontrado em: {caminho}")
                break

        if mapa is None:
            raise ValueError(f"Mapa '{map_name}' não encontrado no projeto.")

        def percorrer(uris, trilha):
            for uri in uris:
                caminho = nomes_zip.get(uri.replace("CIMPATH=", "").strip().lower())
                if not caminho:
                    print(f"[AVISO] Caminho não encontrado no zip: {uri}")
                    continue

                dados = _ler_json(aprx_zip, caminho)
                if not dados:
                    continue

                tipo = dados.get("type", "")
                nome = dados.get("name", os.path.basename(caminho).replace(".json", ""))

                if tipo == "CIMGroupLayer":
                    percorrer(dados.get("layers", []), trilha + [nome])
                    continue

                ft = dados.get("featureTable")
                dc = ft.get("dataConnection", {}) if isinstance(ft, dict) else {}
                tabela = (dc.get("dataset") or dc.get("datasetName")) if isinstance(dc, dict) else None

                if not tabela:
                    print(f"[AVISO] '{nome}' ({tipo}) sem tabela de banco; ignorada.")
                    continue

                camadas_publicaveis.append({
                    "nome_camada": nome,
                    "tabela_banco": tabela,
                    "grupo_pai": trilha[-1] if trilha else None,
                    "hierarquia": " > ".join(trilha + [nome]),
                })

        percorrer(mapa.get("layers", []), [])

    return camadas_publicaveis

def extrair_origem_completa(tabela_completa: str):
    partes = tabela_completa.split(".")
    if len(partes) >= 3:
        banco, schema, tabela = partes[0], partes[1], partes[2]
    elif len(partes) == 2:
        if partes[0].lower() == "main":
            banco, schema, tabela = PG_DB, "public", partes[1]
        else:
            banco, schema, tabela = PG_DB, partes[0], partes[1]
    else:
        banco, schema, tabela = PG_DB, "public", partes[0]

    tabela = re.sub(r"^[%#$]", "", tabela)
    return banco, schema, tabela

def localizar_origem_postgres(engine, schema_sugerido, nome_tabela):
    """Descobre o schema e o nome real da tabela no Postgres (case-insensitive)"""
    if schema_sugerido and schema_sugerido.lower() == "main":
        schema_sugerido = None

    query = text("""
        SELECT table_schema, table_name 
        FROM information_schema.tables 
        WHERE table_name ILIKE :tabela 
          AND table_schema NOT IN ('pg_catalog', 'information_schema')
        ORDER BY 
            (table_schema = :schema_pref) DESC,
            (table_schema = 'public') DESC
        LIMIT 1;
    """)

    with engine.connect() as conn:
        res = conn.execute(query, {
            "tabela": nome_tabela,
            "schema_pref": schema_sugerido or "public"
        }).fetchone()

        if res:
            return res[0], res[1]

    nome_limpo = re.sub(r"^(main|public|sde)_", "", nome_tabela, flags=re.IGNORECASE)
    if nome_limpo != nome_tabela:
        with engine.connect() as conn:
            res = conn.execute(query, {
                "tabela": nome_limpo,
                "schema_pref": schema_sugerido or "public"
            }).fetchone()
            if res:
                return res[0], res[1]

    return None, None

def gerar_geopackage():
    if not os.path.exists(HIERARCHY_FILE):
        raise FileNotFoundError(f"Arquivo '{HIERARCHY_FILE}' não encontrado!")

    with open(HIERARCHY_FILE, "r", encoding="utf-8") as f:
        lista_camadas = json.load(f)

    engines = {}

    def obter_engine(nome_banco):
        if nome_banco not in engines:
            conn_str = f"postgresql+psycopg://{PG_USER}:{PG_PASS}@{PG_HOST}:{PG_PORT}/{nome_banco}"
            engines[nome_banco] = create_engine(conn_str)
        return engines[nome_banco]

    for item in lista_camadas:
        nome_camada = item["nome_camada"]
        origem_banco = item["tabela_banco"]
        hierarquia = item.get("hierarquia", "")

        banco, schema_sugerido, tabela_sugerida = extrair_origem_completa(origem_banco)

        print("-" * 55)
        print(f"[PROCESSANDO] {nome_camada}")
        print(f"  Banco de Dados: {banco}")
        print(f"  Hierarquia:     {hierarquia}")

        try:
            nome_valido_esri = re.sub(r"[^a-zA-Z0-9_]", "_", nome_camada).strip("_")

            engine_camada = obter_engine(banco)

            schema_real, tabela_real = localizar_origem_postgres(engine_camada, schema_sugerido, tabela_sugerida)
            if not schema_real or not tabela_real:
                print(f"  [AVISO] Tabela '{tabela_sugerida}' não foi encontrada no Postgres ('{banco}'). Pulando...")
                continue

            print(f"  Origem SQL:     \"{schema_real}\".\"{tabela_real}\"")
            query_sql = f'SELECT * FROM "{schema_real}"."{tabela_real}";'

            print("  Lendo dados do PostgreSQL...")
            gdf = gpd.read_postgis(query_sql, engine_camada)

            if len(gdf) == 0:
                print("  [AVISO] Tabela vazia. Pulando...")
                continue

            print(f"  Total lido:     {len(gdf)} feições.")

            if gdf.crs is None:
                gdf.set_crs(epsg=4674, inplace=True)
        
            gdf = gdf.to_crs(epsg=3857)
    
            gdf = gdf[gdf.geometry.notnull() & ~gdf.geometry.is_empty]
    
            if gdf.geometry.has_z.any():
                print("  [AJUSTE] Convertendo geometrias 3D para 2D...")
                gdf.geometry = shapely.force_2d(gdf.geometry)
    
            colunas_remover = [c for c in gdf.columns if c.lower() in [
                "objectid", "fid", "globalid", "shape_length", "shape_area", "gdb_geomattr_data"
            ]]
            if colunas_remover:
                gdf = gdf.drop(columns=colunas_remover)  
    
            # Exporta para GeoPackage temporário limpo
            caminho_gpkg = os.path.join(OUTPUT_DIR, f"{nome_valido_esri}.gpkg")
            if os.path.exists(caminho_gpkg):
                try:
                    os.remove(caminho_gpkg)
                except Exception:
                    pass
    
            print("  Exportando para GeoPackage...")
            gdf.to_file(caminho_gpkg, layer=nome_valido_esri, driver="GPKG")
    
            print(f" Geopackage gerado com sucesso em: {caminho_gpkg}")

            # =================================================================
            # GERA O CONFIG.YML PARA O PLANETILER AUTOMATICAMENTE
            # =================================================================
            tipo_geom_raw = set(gdf.geometry.geom_type.dropna())
            if any("Point" in t for t in tipo_geom_raw):
                geom_tipo_yaml = "point"
            elif any("Line" in t for t in tipo_geom_raw):
                geom_tipo_yaml = "line"
            else:
                geom_tipo_yaml = "polygon"

            caminho_gpkg_abs = os.path.abspath(caminho_gpkg)

            conteudo_yaml = f"""schema_name: "{nome_valido_esri}"

sources:
  gpkg_src:
    type: geopackage
    local_path: "{caminho_gpkg_abs}"

layers:
  - id: "{nome_valido_esri}"
    features:
      - source: gpkg_src
        geometry: {geom_tipo_yaml}
        min_zoom: 3
        max_zoom: 14
        tolerance: 0.05
        tolerance_at_max_zoom: 0.0
        min_size: 0.5
        min_size_at_max_zoom: 0.0
"""
            # Grava na raiz como config.yml
            with open("config.yml", "w", encoding="utf-8") as f:
                f.write(conteudo_yaml)

            print(f"  [OK] Arquivo 'config.yml' gerado automaticamente para o Planetiler!")

        except Exception as e:
            print(f"  [ERRO] Falha ao processar camada: {e}")
            continue

def parse_args():
    parser = argparse.ArgumentParser(
        description="Extrai camadas de um projeto ArcGIS Pro (.aprx) e gera GeoPackages a partir do PostGIS."
    )
    # Argumentos OBRIGATÓRIOS
    parser.add_argument(
        "aprx",
        help="Caminho obrigatório do arquivo do projeto ArcGIS Pro (.aprx)"
    )
    parser.add_argument(
        "-m", "--mapa",
        dest="map_name",
        required=True,
        help="Nome obrigatório do Mapa alvo dentro do projeto .aprx"
    )
    # Argumento opcional de saída
    parser.add_argument(
        "-o", "--output",
        dest="output_dir",
        default="./output",
        help="Diretório onde os arquivos gerados serão salvos (padrão: './output')"
    )
    return parser.parse_args()


if __name__ == "__main__":
    inicio = time.perf_counter()
    args = parse_args()

    aprx_path = Path(args.aprx).resolve()
    target_map = args.map_name.strip()
    output_dir = Path(args.output_dir).resolve()

    if not aprx_path.is_file():
        sys.exit(f"[ERRO] O arquivo .aprx não foi encontrado em: {aprx_path}")

    if not target_map:
        sys.exit("[ERRO] O nome do mapa (-m / --mapa) não pode ser vazio.")

    print("=" * 60)
    print(f"APRX Alvo : {aprx_path}")
    print(f"Mapa Alvo : {target_map}")
    print(f"Saída     : {output_dir}")
    print("=" * 60)

    resultado = extrair_relacoes_e_fontes(aprx_path, target_map)

    with open(HIERARCHY_FILE, "w", encoding="utf-8") as f:
        json.dump(resultado, f, ensure_ascii=False, indent=2)

    print(f"\n[OK] {len(resultado)} camadas mapeadas com fonte no banco e hierarquia:\n")
    for r in resultado:
        print(f"  ├─ Camada:  {r['nome_camada']}")
        print(f"  │  Banco:   {r['tabela_banco']}")
        print(f"  │  Árvore:  {r['hierarquia']}")
        print("  │")

    print("\n[INFO] Gerando GeoPackages a partir do PostGIS...")
    gerar_geopackage()

    fim = time.perf_counter()
    print(f"\n[FINALIZADO] Tempo total decorrido: {fim - inicio:.2f} segundos")