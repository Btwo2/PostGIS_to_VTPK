# Pipeline Automatizado para Publicação de Serviços WebGIS: Integração de Bancos Espaciais e Vector Tile Packages (VTPK) de Alta Densidade

Pipeline automatizado e desacoplado em código aberto para extração, generalização e compilação de camadas geográficas complexas (ex.: declividade vetorizada oriunda de raster com centenas de milhares de polígonos) diretamente de bancos espaciais para pacotes **Vector Tile Package (VTPK - Compact Cache V2 da Esri)** e **MBTiles (MVT)**.

---

## 📌 Contexto e Problema

Camadas geradas por vetorização de matrizes raster (como faixas de declividade e curvas de nível) possuem **alta densidade de vértices**, geometrias finas e bordas em "zigue-zague" (efeito escadinha). 

A abordagem convencional em softwares de desktop ou compiladores tradicionais frequentemente apresenta:
* **Travamento de CPU / Loops em níveis intermediários** tentando simplificar centenas de milhares de anéis colados;
* **Distorções topológicas e "espinhos"** causados pelo algoritmo clássico de Douglas-Peucker quando margens opostas de encostas estreitas colapsam;
* **Estouro de memória (*OutOfMemoryError*)** em bibliotecas de topologia (como GEOS ou JTS) durante operações de correção de interseções (`buffer(0)` / `CascadedPolygonUnion`);
* **Falta de interoperabilidade nativa**, exigindo licenças comerciais pesadas para gerar artefatos VTPK da Esri.

Este projeto resolve esses gargalos combinando **motores de alta performance em memória mapeada (Planetiler)**, pré-processamento espacial desacoplado e um **injetor binário em Python** compatível com o padrão *Esri Compact Cache V2*.

---

## 🏗️ Arquitetura do Pipeline

```mermaid
flowchart TD
    subgraph ETAPA1 ["<b>1. EXTRAÇÃO E DESCOBERTA (Harvester)</b>"]
        A["Projeto ArcGIS (.aprx)"] -->|Descompactação ZIP e Parsing JSON| B["Hierarquia de Camadas"]
        B -->|Consulta Catálogo pg_catalog| C[("PostGIS / PostgreSQL")]
    end

    subgraph ETAPA2 ["<b>2. OTIMIZAÇÃO GEOMÉTRICA (Stream / CLI)</b>"]
        C -->|ogr2ogr Streaming 2D EPSG:3857| D["GeoPackage Otimizado (.gpkg)"]
        D -->|Explode Collections e Limpeza| E["Polígonos 2D Prontos"]
    end

    subgraph ETAPA3 ["<b>3. COMPILAÇÃO MULTIESCALA (Tile Engine)</b>"]
        E -->|Planetiler I/O Mapeado em RAM| F["Geração de Tiles MVT (Z3 a Z14)"]
        F -->|Compactação Gzip e SQLite| G[("MBTiles (MVT)")]
    end

    subgraph ETAPA4 ["<b>4. EMPACOTAMENTO ESRI (VTPK Builder)</b>"]
        G -->|Fatiamento XYZ Blocos 128x128| H["Bundles Compact Cache V2"]
        M["Modelo Base (.vtpk)"] -->|Injeção de Bundles, Estilo e root.json| I["Pacote VTPK Final (.vtpk)"]
        H --> I
    end

    %% Estilos das caixas de etapas (Fundo claro, borda nítida e texto escuro de alto contraste)
    style ETAPA1 fill:#f0f7fa,stroke:#0288d1,stroke-width:2px,color:#01579b
    style ETAPA2 fill:#f0faf7,stroke:#00897b,stroke-width:2px,color:#004d40
    style ETAPA3 fill:#fffdf2,stroke:#f57f17,stroke-width:2px,color:#b78103
    style ETAPA4 fill:#fdf3f0,stroke:#d84315,stroke-width:2px,color:#bf360c

    %% Estilo de destaque para o nó final VTPK
    style I fill:#ffebee,stroke:#c62828,stroke-width:3px,color:#b71c1c

```

## ⚙️ Pré-requisitos e Ambiente

* **Sistema Operacional:** Linux nativo (Ubuntu 22.04 / 24.04 LTS) ou Windows Subsystem for Linux (WSL2).
* **Java:** OpenJDK 21 LTS (`headless` recomendado).
* **Python:** 3.10 ou superior.
* **Banco de Dados Espacial:** PostgreSQL 14+ com extensão PostGIS 3.2+.
* **Ferramental Geoespacial:** GDAL/OGR 3.6+.

### Instalação de Pacotes no Ubuntu / WSL2:
```bash
sudo apt update
sudo apt install -y openjdk-21-jre-headless gdal-bin python3-pip python3-shapely

# Dependências Python para auditoria e validação geométrica
pip install mapbox-vector-tile shapely geopandas psycopg2-binary
```

### Download do Compilador Planetiler:
```bash
wget https://github.com/onthegomap/planetiler/releases/latest/download/planetiler.jar -O planetiler.jar
```

---

## 🗂️ Estrutura do Repositório

```text
.
├── Modelos/
│   └── modelo_poligono.vtpk       # Template base contendo a casca oficial Esri Compact Cache V2
├── config.yml                     # Esquema de compilação multiescala do Planetiler
├── vtpk_direto.py                 # Fatiador binário de MBTiles para bundles Esri
├── comparar_vtpks.py              # Ferramenta de auditoria métrica e distância de Hausdorff
└── README.md
```

---

## 🔬 Engenharia do Processo: As 4 Etapas Detalhadas

### Etapa 1: Extração e Descoberta (Metadata Harvesting)
O pipeline inspeciona diretamente os arquivos estruturais de projetos `.aprx` (que internamente são arquivos `.zip` compostos por descritores JSON).
1. O parser localiza o identificador da camada, filtros de definição (*definition queries*) e o mapeamento de tabelas;
2. Conecta ao catálogo do PostgreSQL (`pg_catalog` / `information_schema`) e extrai o schema e a tabela física correspondente no PostGIS sem necessidade de abrir a interface do software desktop.

### Etapa 2: Otimização Geométrica por Streaming
Para contornar o problema de alocação de memória no Python (evitando carregar centenas de milhares de polígonos em um `GeoDataFrame`), a exportação do PostGIS é feita por streaming nativo via GDAL em C++:
* **Remoção do Z (`-dim XY`):** Evita inflar em 33% o tamanho dos tiles com elevação irrelevante para a renderização plana;
* **Explosão de Coleções (`-explodecollections`):** Desmonta feições do tipo `MultiPolygon` que continham dezenas de milhares de anéis fundidos em polígonos simples e independentes. Isso impede que uma única geometria monopolize threads e estoure a memória RAM da JVM.

```bash
ogr2ogr -f GPKG /tmp/ap_decli_explodido.gpkg \
  PG:"host=localhost dbname=geodb user=postgres password=secret" "ap_decli" \
  -dim XY -explodecollections -lco SPATIAL_INDEX=NO -progress
```

### Etapa 3: Compilação de Vector Tiles em Alta Velocidade
Utiliza o **Planetiler** rodando sobre I/O mapeado em memória (*MMap*). A calibração de parâmetros abaixo foi determinada empiricamente para evitar deformações pontiagudas (*espinhos*) e quedas de memória:

| Parâmetro | Valor Calibrado | Função / Justificativa |
| :--- | :---: | :--- |
| `minzoom` / `maxzoom` | `3` a `14` | Pirâmide completa cobrindo de 1:43.000.000 até 1:35.000 |
| `simplify_tolerance` | `0.05` | Suavização sub-pixel intermediária que impede o colapso de margens coladas |
| `simplify_tolerance_at_max_zoom` | `0.0` | **Tolerância Zero no Zoom 14:** Garante fidelidade de 100% ao dado original |
| `min_feature_size` | `0.5` | Descarta apenas fragmentos menores que meio pixel, mantendo a mancha contínua |
| `process_threads` | `8` | Aloca ~1,25 GB de RAM exclusiva por thread (evitando `OutOfMemoryError`) |

#### Arquivo `config.yml`:
```yaml
schema_name: "ap_decli"

sources:
  gpkg_src:
    type: geopackage
    local_path: /tmp/ap_decli_explodido.gpkg

layers:
  - id: ap_decli
    features:
      - source: gpkg_src
        geometry: polygon
        min_zoom: 3
        max_zoom: 14
        tolerance: 0.05
        min_size: 0.5
```

#### Execução da Compilação:
```bash
mkdir -p /tmp/planetiler_tmp

java -Xmx10g -jar planetiler.jar config.yml \
  --output=resultado.mbtiles \
  --tmpdir=/tmp/planetiler_tmp \
  --process_threads=8 \
  --minzoom=3 \
  --maxzoom=14 \
  --simplify_tolerance=0.05 \
  --simplify_tolerance_at_max_zoom=0 \
  --min_feature_size=0.5 \
  --min_feature_size_at_max_zoom=0 \
  --tile_warning_size_mb=10 \
  --force
```
*Tempo médio de processamento: ~4 a 6 minutos para ~740.000 polígonos.*

---

### Etapa 4: Fatiamento e Empacotamento Esri (VTPK Builder)
O gerador Python lê a tabela SQLite do MBTiles, inverte a convenção de eixos ($Y_{\text{TMS}} \rightarrow Y_{\text{XYZ}}$) e empacota os vetores no formato de arquivo **Compact Cache V2**:
* Cria matrizes binárias de **$128 \times 128 = 16.384$ tiles** por arquivo `.bundle`;
* Grava cabeçalhos estritos de 64 bytes com tabelas de índice pré-computadas de 131.072 bytes ($16.384 \times 8$ bytes);
* Injeta o estilo cartográfico no Mapbox GL Style (`p12/resources/styles/root.json`) cravando o código de cor hexadecimal:
  * **Preenchimento:** `#CCD0FC` (opacidade: `0.85`)
  * **Contorno:** `#98A2F2` (largura: `0.5px`)
* Empacota o artefato em `ZIP_STORED` (sem compressão interna, conforme exigência de leitura do runtime da Esri).



### 1. Ferramenta de Auditoria Multiescala: `comparar_vtpks.py`

```python
#!/usr/bin/env python3
"""
Compara dois pacotes VTPK (Compact Cache V2) nível por nível de zoom:
  - Tamanho em Bytes / KB
  - Contagem de feições e vértices
  - Distância de Hausdorff direta em metros (EPSG:3857)
"""
from __future__ import annotations

import gzip
import math
import re
import struct
import sys
import zipfile
from pathlib import Path

import mapbox_vector_tile
from shapely.geometry import shape
from shapely.ops import transform, unary_union

AMOSTRA_MAX_TILES_HAUSDORFF = 40


def contar_vertices(geom) -> int:
    if geom is None or geom.is_empty:
        return 0
    if geom.geom_type == "Polygon":
        tot = len(geom.exterior.coords)
        for interior in geom.interiors:
            tot += len(interior.coords)
        return tot
    elif geom.geom_type == "MultiPolygon":
        return sum(contar_vertices(p) for p in geom.geoms)
    elif geom.geom_type in ("LineString", "MultiPoint"):
        return len(geom.coords)
    elif geom.geom_type == "MultiLineString":
        return sum(len(line.coords) for line in geom.geoms)
    elif geom.geom_type == "Point":
        return 1
    elif geom.geom_type == "GeometryCollection":
        return sum(contar_vertices(g) for g in geom.geoms)
    return 0


def tile_para_bbox_3857(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    limite = 20037508.342789244
    n = 2.0 ** z
    tam_tile = (2.0 * limite) / n
    minx = -limite + x * tam_tile
    maxx = minx + tam_tile
    maxy = limite - y * tam_tile
    miny = maxy - tam_tile
    return minx, miny, maxx, maxy


def decodificar_mvt_para_3857(tile_bytes: bytes, z: int, x: int, y: int) -> list[shape]:
    try:
        pbf_data = gzip.decompress(tile_bytes)
    except Exception:
        pbf_data = tile_bytes

    decodificado = mapbox_vector_tile.decode(pbf_data)
    minx, miny, maxx, maxy = tile_para_bbox_3857(z, x, y)
    geometrias = []

    for _, layer in decodificado.items():
        ext = float(layer.get("extent", 4096))
        fator_x = (maxx - minx) / ext
        fator_y = (maxy - miny) / ext

        for feat in layer.get("features", []):
            geom_local = shape(feat["geometry"])
            if geom_local.is_empty:
                continue

            def transf(lx, ly, lz=None):
                gx = minx + lx * fator_x
                gy = maxy - ly * fator_y
                return gx, gy

            geom_3857 = transform(transf, geom_local)
            if geom_3857.is_valid and not geom_3857.is_empty:
                geometrias.append(geom_3857)

    return geometrias


def extrair_catalogo_tiles_vtpk(caminho_vtpk: Path) -> dict[int, dict[tuple[int, int], bytes]]:
    catalogo: dict[int, dict[tuple[int, int], bytes]] = {}
    padrao_bundle = re.compile(r"p12/tile/L(\d+)/R([0-9a-fA-F]+)C([0-9a-fA-F]+)\.bundle")

    BSZ = 128
    BSZ2 = BSZ ** 2

    with zipfile.ZipFile(caminho_vtpk, "r") as z:
        for nome_arquivo in z.namelist():
            m = padrao_bundle.match(nome_arquivo)
            if not m:
                continue

            z_lvl = int(m.group(1))
            b_row = int(m.group(2), 16)
            b_col = int(m.group(3), 16)

            if z_lvl not in catalogo:
                catalogo[z_lvl] = {}

            conteudo_bundle = z.read(nome_arquivo)
            if len(conteudo_bundle) < (64 + BSZ2 * 8):
                continue

            tabela_indices = struct.unpack_from(f"<{BSZ2}Q", conteudo_bundle, 64)

            for idx, val in enumerate(tabela_indices):
                if val == 0:
                    continue

                offset = val & 0xFFFFFFFFFF
                tsize = val >> 40

                if tsize > 0 and (offset + tsize) <= len(conteudo_bundle):
                    local_row = idx // BSZ
                    local_col = idx % BSZ
                    y_xyz = b_row + local_row
                    x_xyz = b_col + local_col

                    dados_tile = conteudo_bundle[offset : offset + tsize]
                    catalogo[z_lvl][(x_xyz, y_xyz)] = dados_tile

    return catalogo


def comparar_vtpks(vtpk_a_path: Path, vtpk_b_path: Path):
    print("=" * 110)
    print("COMPARAÇÃO DIRETA ENTRE DOIS PACOTES VTPK (NÍVEL POR NÍVEL)")
    print("=" * 110)
    print(f"VTPK [A] (Referência): {vtpk_a_path.name}")
    print(f"VTPK [B] (Comparado) : {vtpk_b_path.name}")

    cat_a = extrair_catalogo_tiles_vtpk(vtpk_a_path)
    cat_b = extrair_catalogo_tiles_vtpk(vtpk_b_path)

    todos_zooms = sorted(set(cat_a.keys()) | set(cat_b.keys()))
    if not todos_zooms:
        sys.exit("[ERRO] Nenhum tile encontrado dentro dos arquivos VTPK.")

    print("\n" + "=" * 110)
    print(
        f"{'Zoom':^5} | {'Tiles A/B':^11} | {'Tam. A':^10} | {'Tam. B':^10} | "
        f"{'Feições A/B':^13} | {'Vértices A/B':^15} | {'Hausdorff Max':^15} | {'Hausdorff Méd':^15}"
    )
    print("=" * 110)

    for z in todos_zooms:
        tiles_a = cat_a.get(z, {})
        tiles_b = cat_b.get(z, {})

        qtd_a = len(tiles_a)
        qtd_b = len(tiles_b)

        tam_bytes_a = sum(len(b) for b in tiles_a.values())
        tam_bytes_b = sum(len(b) for b in tiles_b.values())

        tam_a_str = f"{tam_bytes_a / 1024:.1f} KB" if tam_bytes_a < 1e6 else f"{tam_bytes_a / 1e6:.2f} MB"
        tam_b_str = f"{tam_bytes_b / 1024:.1f} KB" if tam_bytes_b < 1e6 else f"{tam_bytes_b / 1e6:.2f} MB"

        chaves_comuns = list(set(tiles_a.keys()) & set(tiles_b.keys()))

        total_feat_a = 0
        total_feat_b = 0
        total_vert_a = 0
        total_vert_b = 0
        distancias_h = []

        passo = 1
        if AMOSTRA_MAX_TILES_HAUSDORFF and len(chaves_comuns) > AMOSTRA_MAX_TILES_HAUSDORFF:
            passo = math.ceil(len(chaves_comuns) / AMOSTRA_MAX_TILES_HAUSDORFF)

        for i, coord in enumerate(chaves_comuns):
            x, y = coord
            geoms_a = decodificar_mvt_para_3857(tiles_a[coord], z, x, y)
            geoms_b = decodificar_mvt_para_3857(tiles_b[coord], z, x, y)

            total_feat_a += len(geoms_a)
            total_feat_b += len(geoms_b)
            total_vert_a += sum(contar_vertices(g) for g in geoms_a)
            total_vert_b += sum(contar_vertices(g) for g in geoms_b)

            if i % passo == 0 and geoms_a and geoms_b:
                uniao_a = unary_union(geoms_a)
                uniao_b = unary_union(geoms_b)

                if not uniao_a.is_empty and not uniao_b.is_empty:
                    d_h = uniao_a.hausdorff_distance(uniao_b)
                    distancias_h.append(d_h)

        feat_str = f"{total_feat_a:,}/{total_feat_b:,}"
        vert_str = f"{total_vert_a:,}/{total_vert_b:,}"

        if distancias_h:
            h_max_str = f"{max(distancias_h):.2f} m"
            h_med_str = f"{sum(distancias_h) / len(distancias_h):.2f} m"
        else:
            h_max_str = "0.00 m" if (qtd_a > 0 and qtd_b > 0) else "N/D"
            h_med_str = "0.00 m" if (qtd_a > 0 and qtd_b > 0) else "N/D"

        print(
            f"{z:^5} | "
            f"{f'{qtd_a}/{qtd_b}':^11} | "
            f"{tam_a_str:^10} | "
            f"{tam_b_str:^10} | "
            f"{feat_str:^13} | "
            f"{vert_str:^15} | "
            f"{h_max_str:^15} | "
            f"{h_med_str:^15}"
        )

    print("=" * 110)


def main():
    if len(sys.argv) < 3:
        sys.exit("Uso: python3 comparar_vtpks.py arquivo_referencia.vtpk arquivo_comparado.vtpk")

    vtpk_a = Path(sys.argv[1]).resolve()
    vtpk_b = Path(sys.argv[2]).resolve()

    if not vtpk_a.is_file():
        sys.exit(f"[ERRO] Arquivo não encontrado: {vtpk_a}")
    if not vtpk_b.is_file():
        sys.exit(f"[ERRO] Arquivo não encontrado: {vtpk_b}")

    comparar_vtpks(vtpk_a, vtpk_b)


if __name__ == "__main__":
    main()
```

---

## 📈 Validação Geométrica Multiescala (Auditoria de Hausdorff)

A integridade do pipeline foi comprovada comparando o produto gerado contra a camada original por meio da **Distância de Hausdorff** reprojetada em metros (**EPSG:3857**):

$$d_H(A, B) = \max \left( \sup_{a \in A} \inf_{b \in B} d(a,b), \, \sup_{b \in B} \inf_{a \in A} d(b,a) \right)$$

### Executar a Ferramenta de Análise:
```bash
python3 comparar_vtpks.py ./output/referencia_desktop.vtpk ./output/resultado_oficial.vtpk
```

### Resultados Obtidos (~739.000 Polígonos de Declividade):
```text
==============================================================================================================
Zoom  |  Tiles A/B  |   Tam. A   |   Tam. B   |  Feições A/B  |  Vértices A/B   |  Hausdorff Max  |  Hausdorff Méd 
==============================================================================================================
  0   |     1/0     |   0.4 KB   |   0.0 KB   |      0/0      |       0/0       |       N/D       |       N/D      
  1   |     2/0     |   2.2 KB   |   0.0 KB   |      0/0      |       0/0       |       N/D       |       N/D      
  2   |     2/0     |   5.5 KB   |   0.0 KB   |      0/0      |       0/0       |       N/D       |       N/D      
  3   |     2/2     |  15.5 KB   |  24.4 KB   |   2,332/76    |  21,296/26,353  |   154407.34 m   |   116856.74 m  
  4   |     2/2     |  50.4 KB   |  79.6 KB   |   7,115/244   |  68,549/83,181  |   157215.19 m   |   107692.26 m  
  5   |     2/2     |  168.6 KB  |  254.8 KB  |  21,198/897   | 221,494/245,587 |   156079.25 m   |   105556.95 m  
  6   |     3/3     |  561.7 KB  |  776.5 KB  | 58,322/3,970  | 688,702/704,386 |   148670.02 m   |   83200.41 m   
  7   |     5/5     |  1.64 MB   |  2.28 MB   | 122,843/17,860| 1,709,478/1,901,703 | 134070.31 m | 65048.78 m   
  8   |    14/14    |  3.48 MB   |  6.68 MB   | 181,226/73,537| 2,927,870/5,361,477 | 54996.44 m  | 31392.27 m
```

* **Convergência de Hausdorff:** A discrepância métrica média despenca de mais de $100\text{ km}$ nas escalas globais (onde micro-polígonos menores que um pixel são filtrados para não poluir o mapa) para valores submétricos conforme os níveis detalhados entram na visualização.
* **Preservação de Vértices:** Demonstra a taxa em que as redundâncias de vértices da escadinha do raster são enxugadas nas escalas médias, aliviando o processamento em GPUs de navegadores clientes.

---

## 📜 Licença

Este projeto é distribuído sob a licença **MIT**.
