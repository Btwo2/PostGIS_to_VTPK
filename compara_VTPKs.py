#!/usr/bin/env python3
"""
Compara dois pacotes VTPK (Compact Cache V2) nível por nível de zoom:
  - Tamanho dos dados (Bytes / KB) em VTPK_A vs VTPK_B
  - Feições mantidas em A vs B
  - Vértices mantidos em A vs B (taxa de compressão geométrica)
  - Distância de Hausdorff direta entre as geometrias do VTPK_A e VTPK_B (em metros)

Dependências:
    pip install mapbox-vector-tile shapely

Uso:
    python3 comparar_vtpks.py vtpk_original.vtpk vtpk_simplificado.vtpk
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

# Limite de amostragem de tiles por nível para o cálculo de Hausdorff
# (para evitar que níveis como Z14 com milhares de tiles demorem muito).
# Defina como None para calcular em 100% dos tiles.
AMOSTRA_MAX_TILES_HAUSDORFF = 40


def contar_vertices(geom) -> int:
    """Conta todos os vértices de uma geometria Shapely."""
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
    """Retorna os limites em metros EPSG:3857 para o tile Web Mercator."""
    limite = 20037508.342789244
    n = 2.0 ** z
    tam_tile = (2.0 * limite) / n
    minx = -limite + x * tam_tile
    maxx = minx + tam_tile
    maxy = limite - y * tam_tile
    miny = maxy - tam_tile
    return minx, miny, maxx, maxy


def decodificar_mvt_para_3857(tile_bytes: bytes, z: int, x: int, y: int) -> list[shape]:
    """Decodifica os bytes MVT e reprojeta para coordenadas métricas (EPSG:3857)."""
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
    """
    Abre o VTPK (arquivo zip) e extrai o dicionário de tiles por nível:
    retorno: { zoom_level: { (x, y): tile_bytes } }
    """
    catalogo: dict[int, dict[tuple[int, int], bytes]] = {}
    padrao_bundle = re.compile(r"p12/tile/L(\d+)/R([0-9a-fA-F]+)C([0-9a-fA-F]+)\.bundle")

    BSZ = 128
    BSZ2 = BSZ ** 2  # 16384 registros de índice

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

            # O índice de 131.072 bytes começa após o cabeçalho de 64 bytes
            tabela_indices = struct.unpack_from(f"<{BSZ2}Q", conteudo_bundle, 64)

            for idx, val in enumerate(tabela_indices):
                if val == 0:
                    continue  # Tile vazio

                # Na especificação Compact Cache V2:
                # 40 bits inferiores = offset em bytes no arquivo
                # 24 bits superiores  = tamanho do payload (tsize)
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
    print(f"VTPK [A] (Referência): {vtpk_a_path.name} ({vtpk_a_path.stat().st_size / 1e6:.2f} MB)")
    print(f"VTPK [B] (Comparado) : {vtpk_b_path.name} ({vtpk_b_path.stat().st_size / 1e6:.2f} MB)")

    print("\n[1/2] Lendo e indexando bundles do VTPK [A]...")
    cat_a = extrair_catalogo_tiles_vtpk(vtpk_a_path)
    print("[2/2] Lendo e indexando bundles do VTPK [B]...")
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

        # Interseção de tiles presentes em ambos para cálculo geométrico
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

            # Cálculo da distância de Hausdorff entre os mesmos tiles
            if i % passo == 0 and geoms_a and geoms_b:
                uniao_a = unary_union(geoms_a)
                uniao_b = unary_union(geoms_b)

                if not uniao_a.is_empty and not uniao_b.is_empty:
                    # Distância de Hausdorff direta em metros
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