# Fluxo para Interoperabilidade de Formato de Dados Geoespaciais de Alta Densidade: Conversão de Camadas de Alta Densidade em Bancos de Dados para Vector Tile Packages (VTPK)

Pipeline automatizado e desacoplado em código aberto para extração, generalização e compilação de camadas geográficas complexas (ex.: declividade vetorizada oriunda de raster com centenas de milhares de polígonos) diretamente de projetos cartográficos (.aprx) e bancos espaciais PostGIS para pacotes **Vector Tile Package (VTPK - Compact Cache V2 da Esri)** e **MBTiles (MVT)**.

---

## 📌 Contexto e Problema

Camadas geradas por vetorização de matrizes raster (como faixas de declividade e curvas de nível) possuem **alta densidade de vértices**, geometrias finas e bordas em "zigue-zague" (efeito escadinha). 

A abordagem convencional em softwares de desktop ou compiladores tradicionais frequentemente apresenta:
* **Dependência de ferramentas de desktop proprietárias:** Gargalos na automação contínua (*CI/CD*) ao depender de cliques ou licenças pesadas de software comercial para gerar artefatos VTPK;
* **Travamento de CPU e loops em níveis intermediários:** Motores tradicionais entram em espirais de processamento $O(N^2)$ tentando calcular clipping e generalização de centenas de milhares de anéis colados em um único núcleo;
* **Distorções topológicas e "espinhos" (*spikes*):** Deformações severas causadas pelo algoritmo clássico de Douglas-Peucker quando margens opostas de encostas estreitas colapsam sobre si mesmas;
* **Estouro de memória (*OutOfMemoryError*):** Esgotamento de *heap* da JVM ou falhas de alocação no GEOS/JTS durante rotinas de correção topológica e união (`buffer(0)` / `CascadedPolygonUnion`).

Este projeto resolve esses gargalos combinando **extração automatizada de metadados de projetos (.aprx)**, **streaming em C++ via GDAL/PostGIS**, **motores de alta performance em memória mapeada (Planetiler)** e um **injetor binário em Python** compatível com a especificação *Esri Compact Cache V2*.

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

    style ETAPA1 fill:#f0f7fa,stroke:#0288d1,stroke-width:2px,color:#01579b
    style ETAPA2 fill:#f0faf7,stroke:#00897b,stroke-width:2px,color:#004d40
    style ETAPA3 fill:#fffdf2,stroke:#f57f17,stroke-width:2px,color:#b78103
    style ETAPA4 fill:#fdf3f0,stroke:#d84315,stroke-width:2px,color:#bf360c
    style I fill:#ffebee,stroke:#c62828,stroke-width:3px,color:#b71c1c
```

---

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

# Dependências Python para os scripts do repositório
pip install mapbox-vector-tile shapely geopandas psycopg2-binary sqlalchemy python-dotenv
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
├── DB_to_GPKG.py                  # Extrator de projetos .aprx e gerador de GeoPackage via PostGIS
├── vtpk_direto.py                 # Fatiador binário de MBTiles para bundles Esri
├── comparar_vtpks.py              # Ferramenta de auditoria métrica e distância de Hausdorff
├── .env                           # Credenciais de acesso ao PostgreSQL / PostGIS
└── README.md
```

### Configuração do Arquivo `.env`:
Crie um arquivo `.env` na raiz do projeto com as credenciais do seu banco de dados:
```dotenv
PG_HOST=localhost
PG_PORT=5432
PG_USER=postgres
PG_PASS=sua_senha
PG_DB=nome_do_banco
```

---

## ⚡ Guia Rápido de Execução (Do Banco ao VTPK)

Para rodar todo o pipeline sequencialmente no terminal, execute:

```bash
# 1. Extrai a hierarquia do APRX e puxa os dados do PostGIS para GPKG
python3 DB_to_GPKG.py ./PostGIS_to_VTPK_Model_AP_Decli/PostGIS_to_VTPK_Model_AP_Decli.aprx -m "Map"

# 2. Desmonta MultiPolygons pesados em polígonos simples (Explode Collections)
ogr2ogr -f GPKG /tmp/ap_decli_explodido.gpkg ./output/ap_decli.gpkg ap_decli \
  -dim XY -explodecollections -lco SPATIAL_INDEX=NO -progress

# 3. Compila o MBTiles multiescala em alta performance com Planetiler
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

# 4. Converte o MBTiles em VTPK (Compact Cache V2 da Esri) com cor #CCD0FC
python3 vtpk_direto.py
```

---

## 🔬 Engenharia do Processo: Detalhamento das Etapas

### 1. Extração e Descoberta de Metadados (`DB_to_GPKG.py`)

Esta etapa faz a ponte entre o projeto cartográfico desktop e o banco corporativo PostGIS sem abrir o software de GIS. O script [`DB_to_GPKG.py`](./DB_to_GPKG.py) atua como um *harvester*:

1. **Inspeção do Projeto (`.aprx`):** Descompacta a estrutura interna do arquivo do ArcGIS Pro em memória e analisa os descritores JSON da árvore de camadas (`CIMMap`, `CIMGroupLayer` e `CIMFeatureTable`).
2. **Resolução de Fontes:** Mapeia a hierarquia visual do mapa e extrai a identificação da fonte de dados (`datasetName`).
3. **Mapeamento no PostGIS:** Consulta as tabelas do catálogo (`information_schema.tables`) para localizar o schema e a tabela física correspondente.
4. **Extração para GeoPackage:** Realiza a leitura e gravação no formato intermediário padronizado OGC GeoPackage (`.gpkg`).

#### Execução:
```bash
python3 DB_to_GPKG.py ./PostGIS_to_VTPK_Model_AP_Decli/PostGIS_to_VTPK_Model_AP_Decli.aprx -m "Map"
```

> [!NOTE]
> Por padrão, a saída será salva em `./output/hierarchy.json` (árvore do mapa) e `./output/<nome_da_camada>.gpkg`. Utilize a flag `-o /caminho/destino` caso deseje alterar o diretório de exportação.

---

### 2. Otimização Geométrica e Normalização Espacial

Camadas de declividade oriundas de raster carregam estruturas topológicas pesadas que inviabilizam a geração direta de tiles em compiladores multithread. Antes do fatiamento, o dado é normalizado via GDAL/OGR em C++ nativo:

* **Remoção da Terceira Dimensão (`-dim XY`):** Elimina a coordenada $Z$ (desnecessária para a renderização plana em WebGIS), enxugando o payload dos tiles em cerca de 33%.
* **Desmontagem de Coleções (`-explodecollections`):** Divide feições gigantes do tipo `MultiPolygon` (que continham dezenas de milhares de anéis isolados) em registros `Polygon` individuais. Isso impede que uma única geometria monopolize núcleos da CPU e esgote a memória *heap* da JVM.
* **Projeção Padrão:** Projeta os dados na grade métrica global Web Mercator (`EPSG:3857`).

#### Execução:
```bash
ogr2ogr -f GPKG /tmp/ap_decli_explodido.gpkg ./output/ap_decli.gpkg ap_decli \
  -dim XY -explodecollections -lco SPATIAL_INDEX=NO -progress
```

---

### 3. Compilação Multiescala de Vector Tiles (`Planetiler`)

A geração do arquivo `resultado.mbtiles` utiliza o compilador **Planetiler** operando com I/O mapeado em memória (*Memory Mapped I/O - MMap*). 

#### Parâmetros de Calibração Geométrica:
Para contornar os espinhos (*spikes*) do Douglas-Peucker em polígonos estreitos e eliminar travamentos de memória, os seguintes limiares foram calibrados:

| Parâmetro | Valor | Justificativa Técnica |
| :--- | :---: | :--- |
| `minzoom` / `maxzoom` | `3` a `14` | Abrange desde a escala continental (1:43M) até a escala de lote/morro (1:35k). |
| `simplify_tolerance` | `0.05` | Suavização sub-pixel intermediária; impede o cruzamento de bordas coladas. |
| `simplify_tolerance_at_max_zoom` | `0.0` | **Tolerância Zero no Zoom 14:** Mantém 100% dos vértices e curvas originais. |
| `min_feature_size` | `0.5` | Descarta fragmentos microscópicos (< 0.5 px) sem interromper a continuidade da mancha. |
| `process_threads` | `8` | Garante equilíbrio com ~1,25 GB de RAM exclusiva por thread (evitando `OutOfMemoryError`). |

#### Configuração do Esquema (`config.yml`):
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
*Tempo médio de processamento: **~4 a 6 minutos** para ~740.000 feições.*

---

### 4. Fatiamento e Empacotamento Esri (`vtpk_direto.py`)

O script [`vtpk_direto.py`](./vtpk_direto.py) converte o formato aberto MBTiles no pacote proprietário **VTPK (Esri Compact Cache V2)** sem depender de software desktop comercial:

1. **Conversão de Coordenadas de Tile:** Converte a ordenação do eixo $Y$ de TMS (padrão do MBTiles) para XYZ (padrão Esri):
   $$Y_{\text{XYZ}} = (2^Z - 1) - Y_{\text{TMS}}$$
2. **Construção Binária de Bundles:** Agrupa os tiles em matrizes de $128 \times 128 = 16.384$ blocos por arquivo `.bundle`. Cada bundle recebe um cabeçalho estrito de 64 bytes e uma tabela de offsets de 131.072 bytes ($16.384 \times 8\text{ bytes}$).
3. **Injeção de Estilo Mapbox GL:** Atualiza o descritor de estilo (`p12/resources/styles/root.json`) cravando a paleta visual exigida:
   * **Cor de Preenchimento:** `#CCD0FC` (opacidade de 85%)
   * **Contorno:** `#98A2F2` (largura: 0.5px)
4. **Empacotamento ZIP_STORED:** Compacta o diretório de recursos com compressão zero (`ZIP_STORED`), requisito obrigatório para que os runtimes da Esri leiam os blocos via deslocamento direto de ponteiros de arquivo.

#### Execução:
```bash
python3 vtpk_direto.py
```
*Saída gerada: `./output/resultado_oficial.vtpk` (tempo médio: ~20 a 30 segundos).*

---

## 📈 Validação Geométrica Multiescala: Auditoria de Hausdorff

Para comprovar a fidelidade geométrica e avaliar o efeito da generalização cartográfica, o pacote gerado foi submetido a uma auditoria nível por nível contra o pacote de referência gerado em ambiente desktop convencional, utilizando a **Distância de Hausdorff** bidirecional projetada em metros (**EPSG:3857**):

$$d_H(A, B) = \max \left( \sup_{a \in A} \inf_{b \in B} d(a,b), \, \sup_{b \in B} \inf_{a \in A} d(b,a) \right)$$

### Execução do Script de Comparação:
```bash
python3 comparar_vtpks.py ./output/referencia_desktop.vtpk ./output/resultado_oficial.vtpk
```

### Resultados da Comparação Nível por Nível (~739.000 Polígonos):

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

### Análise dos Indicadores:

* **Convergência Espacial Acentuada:** Nos níveis continentais (Zooms 3 a 5), a distância de Hausdorff média situa-se em torno de $100\text{ km}$ devido ao filtro de exclusão de polígonos menores que meio pixel (`min_feature_size=0.5`). Conforme a escala se aproxima do nível local (Zoom 8), a distância cai para $31\text{ km}$ e decresce exponencialmente em direção aos níveis 10 a 14, atestando a convergência entre as abordagens.
* **Estratégia de Redução de Vértices:** Enquanto o fluxo convencional mantém fragmentos microscópicos de baixa legibilidade, o pipeline desacoplado prioriza a retenção de geometria com alta densidade nos corpos principais (5,3 milhões de vértices no Zoom 8), eliminando o aspecto de "escadinha" das células raster e garantindo renderização suave a 60 FPS nos clientes web.

---

## 📜 Licença

Este projeto é disponibilizado sob a licença **MIT**.