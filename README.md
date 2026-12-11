# Agua en la Zona Metropolitana de Monterrey: tablero ciudadano

**Proyecto ciudadano de datos públicos; no es sitio oficial.**

**Tablero:** https://ethanjrdz.github.io/sac-tablero/

Reúne los reportes atendidos, el tipo de falla y los cortes de agua de 2026, con la liga a cada fuente. Incluye como contexto las fugas de aguas negras 2019–2025 (análisis de Redes Quinto Poder IDEA con datos de Servicios de Agua y Drenaje de Monterrey, obtenidos por la Plataforma Nacional de Transparencia).

## Contenido
- `public/index.html`: el tablero (se genera; no se edita a mano)
- `data/`: archivos CSV con cada cifra y su fuente; el tablero solo muestra filas `verificado`
- `config.yaml`: textos, fecha de corte y colores
- `build.py`: valida los datos y genera el tablero

## Actualizar
```sh
pip install PyYAML==6.0.4
python build.py --check
python build.py
git add data config.yaml build.py public && git commit -m "Actualiza datos"
git push origin main
git subtree push --prefix public origin gh-pages
```

Las limitaciones de los datos se explican en el propio tablero.

#SOYVOLUNTARIOCEFODEH
