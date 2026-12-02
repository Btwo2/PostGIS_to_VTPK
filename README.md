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