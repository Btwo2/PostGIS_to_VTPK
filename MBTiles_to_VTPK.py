#!/usr/bin/env python3
"""
Converte um arquivo MBTiles (vetorial MVT) em um pacote VTPK (Compact Cache V2 da Esri).

Uso via linha de comando:
    python mbtiles_para_vtpk.py entrada.mbtiles saida.vtpk
    python mbtiles_para_vtpk.py entrada.mbtiles saida.vtpk --modelo ./Modelos/modelo_poligono.vtpk
    python mbtiles_para_vtpk.py entrada.mbtiles saida.vtpk -l ap_decli
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import zipfile
from pathlib import Path


def wgs84_para_web_mercator(lon: float, lat: float) -> tuple[float, float]:
    """Converte coordenadas WGS84 (lon, lat) para Web Mercator EPSG:3857 (x, y)."""
    lat = max(min(lat, 85.0511287798), -85.0511287798)
    x = lon * 20037508.342789244 / 180.0
    y = math.log(math.tan((90.0 + lat) * math.pi / 360.0)) / (math.pi / 180.0)
    y = y * 20037508.342789244 / 180.0
    return x, y


def inspecionar_mbtiles(caminho_mbtiles: Path) -> dict:
    """Extrai informações cruciais do MBTiles: camadas, minzoom, maxzoom e bounds."""
    info = {
        "camada_nome": None,
        "minzoom": 0,
        "maxzoom": 14,
        "bounds": None,
    }
    with sqlite3.connect(caminho_mbtiles) as conn:
        cur = conn.cursor()
        
        # 1. Metadados gerais
        meta = dict(cur.execute("SELECT name, value FROM metadata").fetchall())
        
        # Tenta pegar o nome da camada a partir do json do vector_layers
        if "json" in meta:
            try:
                meta_json = json.loads(meta["json"])
                if "vector_layers" in meta_json and len(meta_json["vector_layers"]) > 0:
                    info["camada_nome"] = meta_json["vector_layers"][0]["id"]
            except Exception:
                pass

        if not info["camada_nome"] and "name" in meta:
            info["camada_nome"] = meta["name"]

        if "bounds" in meta:
            info["bounds"] = meta["bounds"]

        # 2. Zooms reais presentes na tabela de tiles
        cur.execute("SELECT min(zoom_level), max(zoom_level) FROM tiles")
        row = cur.fetchone()
        if row and row[0] is not None:
            info["minzoom"] = row[0]
            info["maxzoom"] = row[1]

    return info


def fatiar_mbtiles_para_bundles(caminho_mbtiles: Path, pasta_tile_destino: Path) -> None:
    """Converte os tiles do MBTiles para a estrutura de bundles Compact Cache V2 da Esri."""
    with sqlite3.connect(caminho_mbtiles) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles")
        linhas = cursor.fetchall()

    if not linhas:
        raise RuntimeError("O arquivo MBTiles não contém nenhum tile na tabela 'tiles'.")

    bundles = {}
    for z, tile_col, tile_row_tms, tile_data in linhas:
        # Conversão de TMS (MBTiles) para XYZ (padrão Esri / Google)
        y_xyz = (1 << z) - 1 - tile_row_tms
        x_xyz = tile_col

        b_row = (y_xyz // 128) * 128
        b_col = (x_xyz // 128) * 128

        chave = (z, b_row, b_col)
        if chave not in bundles:
            bundles[chave] = {}
        bundles[chave][(y_xyz % 128, x_xyz % 128)] = tile_data

    BSZ = 128
    BSZ2 = BSZ ** 2       # 16.384 tiles por bundle
    IDXSZ = BSZ2 * 8      # 131.072 bytes de tabela de índice

    for (z, b_row, b_col), tiles in bundles.items():
        pasta_lvl = pasta_tile_destino / f"L{z:02d}"
        pasta_lvl.mkdir(parents=True, exist_ok=True)
        caminho_bundle = pasta_lvl / f"R{b_row:04x}C{b_col:04x}.bundle"

        curr_offset = 64 + IDXSZ
        curr_max = 0
        curr_index = [0] * BSZ2
        data_buffer = bytearray()

        for (local_row, local_col), t_data in tiles.items():
            tsize = len(t_data)
            curr_max = max(curr_max, tsize)

            # Prefixo de 4 bytes gravado no corpo
            data_buffer.extend(struct.pack("<I", tsize))
            curr_offset += 4

            # O índice aponta APÓS os 4 bytes (início exato do gzip PBF)
            idx = local_row * BSZ + local_col
            curr_index[idx] = curr_offset + (tsize << 40)

            # Grava o payload do tile
            data_buffer.extend(t_data)
            curr_offset += tsize

        total_file_size = curr_offset

        # Cabeçalho Compact Cache V2 estrito (64 bytes conforme especificação da Esri)
        header = struct.pack("<4I3Q6I",
            3,                # Versão
            BSZ2,             # numRecords (16384)
            curr_max,         # maxRecordSize
            5,                # offsetSize (5 bytes)
            0,                # slackSpace
            total_file_size,  # fileSize
            40,               # userHeaderOffset
            20 + IDXSZ,       # userHeaderSize
            3,                # legacy1
            16,               # legacy2
            BSZ2,             # legacy3
            5,                # legacy4
            IDXSZ             # indexSize (131072)
        )

        index_table = struct.pack(f"<{BSZ2}Q", *curr_index)

        with open(caminho_bundle, "wb") as f:
            f.write(header)
            f.write(index_table)
            f.write(data_buffer)


def sincronizar_metadados_e_estilo(pasta_temp: Path, info: dict, camada_nome: str, cor_hex: str = "#CCD0FC") -> None:
    """Atualiza o style e o root.json herdados do template com as cores, limites e nomes do MBTiles."""
    
    # A) Sincronizar o source-layer e a cor no arquivo de estilo
    style_path = pasta_temp / "p12" / "resources" / "styles" / "root.json"
    if style_path.is_file():
        with open(style_path, "r", encoding="utf-8") as f:
            style = json.load(f)

        if "layers" in style:
            for lyr in style["layers"]:
                # Faz o estilo apontar para a camada do MBTiles
                if lyr.get("source") == "esri":
                    lyr["source-layer"] = camada_nome

                # Define a cor de preenchimento do polígono
                if lyr.get("type") == "fill":
                    if "paint" not in lyr:
                        lyr["paint"] = {}
                    lyr["paint"]["fill-color"] = cor_hex
                    lyr["paint"]["fill-opacity"] = 0.85  # leve transparência opcional

                # Define a cor da borda/contorno do polígono (se existir camada de linha de contorno)
                if lyr.get("type") == "line":
                    if "paint" not in lyr:
                        lyr["paint"] = {}
                    lyr["paint"]["line-color"] = "#98A2F2"  # tom ligeiramente mais escuro para realçar a borda
                    lyr["paint"]["line-width"] = 0.5

        with open(style_path, "w", encoding="utf-8") as f:
            json.dump(style, f, indent=2)

    # B) Atualizar capacidades, escalas e extensão
    root_path = pasta_temp / "p12" / "root.json"
    if root_path.is_file():
        with open(root_path, "r", encoding="utf-8") as f:
            root_data = json.load(f)

        root_data["capabilities"] = "TilesOnly"
        root_data["minScale"] = 295828764.0
        root_data["maxScale"] = 35.2655368
        root_data["minLOD"] = info["minzoom"]
        root_data["maxLOD"] = info["maxzoom"]

        pasta_tilemap = pasta_temp / "p12" / "tilemap"
        if pasta_tilemap.exists():
            shutil.rmtree(pasta_tilemap)

        if info["bounds"]:
            try:
                minx, miny, maxx, maxy = map(float, info["bounds"].split(","))
                xmin, ymin = wgs84_para_web_mercator(minx, miny)
                xmax, ymax = wgs84_para_web_mercator(maxx, maxy)
                root_data["fullExtent"] = {
                    "xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax,
                    "spatialReference": {"wkid": 102100, "latestWkid": 3857}
                }
                root_data["initialExtent"] = root_data["fullExtent"]
            except Exception:
                pass

        with open(root_path, "w", encoding="utf-8") as f:
            json.dump(root_data, f, indent=2)

def converter_mbtiles_para_vtpk(
    caminho_mbtiles: str,
    caminho_vtpk: str,
    caminho_modelo: str | None = None,
    camada_nome: str | None = None
) -> None:
    t0 = time.time()
    mbtiles = Path(caminho_mbtiles).resolve()
    vtpk_saida = Path(caminho_vtpk).resolve()

    if not mbtiles.is_file():
        sys.exit(f"[ERRO] Arquivo MBTiles não encontrado: {mbtiles}")

    # Modelo padrão se não for informado
    if not caminho_modelo:
        pasta_modelos = Path(__file__).parent.resolve()
        modelo = pasta_modelos / "Modelos" / "modelo_poligono.vtpk"
        if not modelo.is_file():
            sys.exit(
                f"[ERRO] Modelo VTPK padrão não encontrado em: {modelo}\n"
                "Passe o modelo explicitamente usando: --modelo /caminho/do/modelo.vtpk"
            )
    else:
        modelo = Path(caminho_modelo).resolve()
        if not modelo.is_file():
            sys.exit(f"[ERRO] Arquivo de modelo não encontrado: {modelo}")

    print(f"\n[info] MBTiles de entrada: {mbtiles}")
    print(f"[info] Modelo VTPK base : {modelo}")

    # Extrai metadados do MBTiles
    info = inspecionar_mbtiles(mbtiles)
    nome_final_camada = camada_nome or info["camada_nome"] or "camada"
    print(f"[info] Camada detectada  : {nome_final_camada} (Zooms: z{info['minzoom']}..z{info['maxzoom']})")

    vtpk_saida.parent.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="vtpk_build_"))

    try:
        # 1. Extrai o esqueleto do modelo
        print(f"\n[1/3] Extraindo o template base '{modelo.name}'...", flush=True)
        with zipfile.ZipFile(modelo, "r") as z:
            z.extractall(tmpdir)

        # 2. Converte e injeta os tiles no formato Compact Cache V2
        pasta_tiles = tmpdir / "p12" / "tile"
        if pasta_tiles.exists():
            shutil.rmtree(pasta_tiles)
        pasta_tiles.mkdir(parents=True, exist_ok=True)

        print("[2/3] Fatiando MBTiles e gravando Compact Cache V2 (.bundle)...", flush=True)
        fatiar_mbtiles_para_bundles(mbtiles, pasta_tiles)

        print("      Sincronizando source-layer no estilo e ajustando escalas...", flush=True)
        sincronizar_metadados_e_estilo(tmpdir, info, nome_final_camada)

        # 3. Compacta o VTPK final (ZIP sem compressão / STORED exigido pelo ArcGIS)
        print(f"[3/3] Empacotando VTPK final '{vtpk_saida.name}'...", flush=True)
        if vtpk_saida.is_file():
            vtpk_saida.unlink()

        with zipfile.ZipFile(vtpk_saida, "w", compression=zipfile.ZIP_STORED) as zip_out:
            for root, _, files in os.walk(tmpdir):
                for file in files:
                    caminho_abs = Path(root) / file
                    rel_path = caminho_abs.relative_to(tmpdir)
                    zip_out.write(caminho_abs, str(rel_path))

        tamanho_mb = vtpk_saida.stat().st_size / (1024 * 1024)
        print(f"\n[SUCESSO] VTPK gerado em {time.time() - t0:.1f} segundos!")
        print(f"Destino: {vtpk_saida} ({tamanho_mb:.2f} MB)\n")

    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Converte um arquivo MBTiles (vetorial) diretamente em um pacote VTPK (Compact Cache V2 da Esri)."
    )
    parser.add_argument("entrada", help="Caminho do arquivo .mbtiles de entrada")
    parser.add_argument("saida", help="Caminho do arquivo .vtpk de saída")
    parser.add_argument("-m", "--modelo", default=None, help="Caminho do modelo .vtpk (padrão: ./Modelos/modelo_poligono.vtpk)")
    parser.add_argument("-l", "--camada", default=None, help="Nome da camada no estilo (se omitido, descobre do MBTiles)")

    args = parser.parse_args()
    converter_mbtiles_para_vtpk(args.entrada, args.saida, args.modelo, args.camada)


if __name__ == "__main__":
    main()