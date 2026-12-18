#!/usr/bin/env python3
"""Genera el tablero ciudadano (public/index.html) a partir de los CSV de data/.

Uso:
    python build.py --check   # solo valida y reporta cobertura; no escribe nada
    python build.py           # valida y, si no hay errores, genera public/index.html

Regla central: solo las filas con estado_verificacion = "verificado" se muestran.
"""
import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import re
import sys
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

import yaml

BASE = Path(__file__).resolve().parent
SALIDA = BASE / "public" / "index.html"

# Textos obligatorios: viven aquí para que no se quiten por accidente en config.yaml
AVISO = "Proyecto ciudadano de datos públicos; no es sitio oficial"
HASHTAG = "#SOYVOLUNTARIOCEFODEH"
SIN_DATO = "sin dato publicado"

ESTADOS = {"verificado", "pendiente", "no_disponible"}
TIPOS_EVENTO = {"programado": "Programado", "emergencia": "Emergencia", "desabasto": "Desabasto"}
FALLAS = [("fuga_banqueta_pct", "banqueta", "Banqueta"),
          ("fuga_medidor_pct", "medidor", "Medidor"),
          ("fuga_calle_pct", "calle", "Calle")]

COMUNES = ["id", "fuente_titulo", "fuente_url", "fecha_publicacion", "fecha_captura", "estado_verificacion"]
COLUMNAS = {
    "boletines": COMUNES + ["mes", "periodo_texto", "total_reportes", "fugas_agua_potable",
                            "reportes_drenaje", "resueltos_48h", "pct_resuelto_48h", "fuga_banqueta_pct",
                            "fuga_medidor_pct", "fuga_calle_pct", "tipo_fuente", "alcance_pct_48h",
                            "fuente2_titulo", "fuente2_url", "nota_publica", "valores_calculados"],
    "eventos_cortes": COMUNES + ["fecha_inicio", "fecha_fin", "tipo", "municipios", "num_colonias",
                                 "num_colonias_precision", "colonias_lista", "causa", "tipo_fuente",
                                 "fuente2_titulo", "fuente2_url", "nota_publica"],
    "contexto_drenaje_rqp": COMUNES + ["tipo", "anio", "periodo_texto", "municipio",
                                       "fugas_aguas_negras", "dato_original"],
}
# Columnas con cifras o contenido que una fila "no_disponible" no puede traer
CIFRAS = ["total_reportes", "fugas_agua_potable", "reportes_drenaje", "resueltos_48h",
          "pct_resuelto_48h", "fuga_banqueta_pct", "fuga_medidor_pct", "fuga_calle_pct"]
# Apuntes internos de trabajo: no se publican ni se descargan
PRIVADAS = {"notas"}

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


# ---------------------------------------------------------------- utilidades

def numero(texto):
    """'12095' -> 12095, '48.6' -> 48.6, '' -> None."""
    if texto is None or texto.strip() == "":
        return None
    valor = float(texto)
    return int(valor) if valor.is_integer() and "." not in texto else valor


def miles(n):
    """Formato es-MX: coma de miles y punto decimal."""
    return SIN_DATO if n is None else f"{n:,}"


def porcentaje(n):
    return SIN_DATO if n is None else f"{n:g}%"


def a_fecha(texto):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto or ""):
        raise ValueError(f"fecha con formato inválido: {texto!r}")
    return dt.date.fromisoformat(texto)


def fecha_larga(texto):
    f = a_fecha(texto)
    return f"{f.day} de {MESES[f.month - 1]} de {f.year}"


def es_url(texto):
    return bool(re.match(r"https?://[^\s\"<>]+$", texto or ""))


def meses_entre(inicio, fin):
    a, m = map(int, inicio.split("-"))
    salida = []
    while f"{a:04d}-{m:02d}" <= fin:
        salida.append(f"{a:04d}-{m:02d}")
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
    return salida


# ---------------------------------------------------------------- lectura y validación

def leer_config():
    with open(BASE / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def leer_datos(carpeta):
    datos = {}
    for nombre in COLUMNAS:
        with open(carpeta / f"{nombre}.csv", encoding="utf-8-sig", newline="") as f:
            lector = csv.DictReader(f)
            datos[nombre] = {"campos": lector.fieldnames or [],
                             "filas": [{k: (v or "").strip() for k, v in r.items()} for r in lector]}
    return datos


def validar(datos, cfg):
    """Devuelve (errores, avisos). Con un solo error no se genera el tablero."""
    errores, avisos = [], []
    corte = a_fecha(cfg["fecha_corte"])
    if len(cfg.get("como_leer", [])) != 5:
        errores.append("config.yaml: 'como_leer' debe tener exactamente 5 líneas")

    for nombre, tabla in datos.items():
        faltan = [c for c in COLUMNAS[nombre] if c not in tabla["campos"]]
        if faltan:
            errores.append(f"{nombre}.csv: faltan columnas {faltan}")
            continue
        vistos = set()
        for r in tabla["filas"]:
            ref = f"{nombre} {r['id'] or '(sin id)'}"
            if not r["id"] or r["id"] in vistos:
                errores.append(f"{ref}: id vacío o repetido")
            vistos.add(r["id"])
            estado = r["estado_verificacion"]
            if estado not in ESTADOS:
                errores.append(f"{ref}: estado_verificacion inválido {estado!r}")
            if estado == "pendiente":
                avisos.append(f"{ref}: pendiente, no se publica")
            if estado == "no_disponible":
                con_cifra = [c for c in CIFRAS if r.get(c)]
                if con_cifra:
                    errores.append(f"{ref}: marcado no_disponible pero trae cifras en {con_cifra}")
            if estado != "verificado":
                continue

            # URL y fechas de cada fila publicada
            if not es_url(r["fuente_url"]):
                errores.append(f"{ref}: verificado sin URL válida")
            if r.get("fuente2_url") and not es_url(r["fuente2_url"]):
                errores.append(f"{ref}: fuente2_url no es una URL válida")
            if not r["fuente_titulo"]:
                errores.append(f"{ref}: sin título de fuente")
            try:
                publicada, captura = a_fecha(r["fecha_publicacion"]), a_fecha(r["fecha_captura"])
                if publicada > captura:
                    errores.append(f"{ref}: se capturó antes de publicarse")
                if captura > corte:
                    errores.append(f"{ref}: captura posterior a la fecha de corte; actualiza fecha_corte")
            except ValueError as e:
                errores.append(f"{ref}: {e}")

            try:
                VALIDADORES[nombre](r, ref, cfg, errores)
            except ValueError as e:
                errores.append(f"{ref}: {e}")

    if not errores:
        validar_sumas(datos, errores, avisos)
    return errores, avisos


def validar_boletin(r, ref, cfg, errores):
    anio = str(cfg["anio"])
    if not re.fullmatch(rf"{anio}-(0[1-9]|1[0-2]|Q[1-4])", r["mes"]):
        errores.append(f"{ref}: mes inválido {r['mes']!r}")
    for c in CIFRAS:
        v = numero(r[c])
        if v is None:
            continue
        if v < 0:
            errores.append(f"{ref}: {c} negativo")
        if "pct" in c and v > 100:
            errores.append(f"{ref}: {c} mayor a 100")
    total, agua, drenaje = (numero(r[c]) for c in ("total_reportes", "fugas_agua_potable", "reportes_drenaje"))
    if None not in (total, agua, drenaje) and total != agua + drenaje:
        errores.append(f"{ref}: total {total} distinto de {agua} + {drenaje}")
    fallas = [numero(r[c]) for c, _, _ in FALLAS]
    if any(v is not None for v in fallas):
        if None in fallas or not 99 <= sum(fallas) <= 101:
            errores.append(f"{ref}: porcentajes por tipo de falla incompletos o no suman 100")
    if r["tipo_fuente"] not in ("oficial", "prensa"):
        errores.append(f"{ref}: tipo_fuente debe ser oficial o prensa")
    if r["pct_resuelto_48h"] and r["alcance_pct_48h"] not in ("fugas_agua_potable", "todos_los_reportes"):
        errores.append(f"{ref}: falta decir a qué aplica el % en 48 h")


def validar_evento(r, ref, cfg, errores):
    inicio = a_fecha(r["fecha_inicio"])
    if inicio.year != cfg["anio"] or inicio > a_fecha(cfg["fecha_corte"]):
        errores.append(f"{ref}: fecha_inicio fuera del año o posterior al corte")
    if r["fecha_fin"] and a_fecha(r["fecha_fin"]) < inicio:
        errores.append(f"{ref}: termina antes de empezar")
    if r["tipo"] not in TIPOS_EVENTO:
        errores.append(f"{ref}: tipo inválido {r['tipo']!r}")
    if not r["municipios"] or not r["causa"]:
        errores.append(f"{ref}: faltan municipios o causa")
    if r["num_colonias"]:
        if not r["num_colonias"].isdigit() or r["num_colonias_precision"] not in ("exacto", "minimo"):
            errores.append(f"{ref}: num_colonias o su precisión inválidos")


def validar_contexto(r, ref, cfg, errores):
    if r["tipo"] not in ("anual", "total", "municipio_acumulado"):
        errores.append(f"{ref}: tipo inválido")
    if not r["fugas_aguas_negras"].isdigit():
        errores.append(f"{ref}: cifra inválida")
    if r["tipo"] == "anual" and not (r["anio"].isdigit() and int(r["anio"]) < cfg["anio"]):
        errores.append(f"{ref}: el contexto histórico solo admite años anteriores a {cfg['anio']}")


VALIDADORES = {"boletines": validar_boletin, "eventos_cortes": validar_evento,
               "contexto_drenaje_rqp": validar_contexto}


def validar_sumas(datos, errores, avisos):
    boletines = verificadas(datos, "boletines")
    meses = [r["mes"] for r in boletines]
    if len(meses) != len(set(meses)):
        errores.append("boletines: hay periodos repetidos")
    por_mes = {r["mes"]: r for r in boletines}
    for mes, r in por_mes.items():
        if "-Q" not in mes:
            continue
        q = int(mes[-1])
        partes = [por_mes.get(f"{mes[:4]}-{m:02d}", {}).get("fugas_agua_potable") for m in range(3 * q - 2, 3 * q + 1)]
        if all(partes) and sum(map(int, partes)) != int(r["fugas_agua_potable"]):
            avisos.append(f"boletines {r['id']}: el trimestre no coincide con la suma de sus meses")
    contexto = verificadas(datos, "contexto_drenaje_rqp")
    anual = sum(int(r["fugas_aguas_negras"]) for r in contexto if r["tipo"] == "anual")
    for r in contexto:
        if r["tipo"] == "total" and anual != int(r["fugas_aguas_negras"]):
            errores.append(f"contexto {r['id']}: total {r['fugas_aguas_negras']} distinto de la suma anual {anual}")


def verificadas(datos, nombre):
    return [r for r in datos[nombre]["filas"] if r["estado_verificacion"] == "verificado"]


# ---------------------------------------------------------------- preparación

def preparar(datos, cfg):
    """Arma lo único que llega al tablero: filas verificadas, sin apuntes internos."""
    publicas = {n: [{k: v for k, v in r.items() if k not in PRIVADAS} for r in verificadas(datos, n)]
                for n in COLUMNAS}
    meses = meses_entre(cfg["mes_inicial"], cfg["mes_final"])
    por_mes = {r["mes"]: r for r in publicas["boletines"]}
    return {
        "publicas": publicas,
        "campos": {n: [c for c in datos[n]["campos"] if c not in PRIVADAS] for n in COLUMNAS},
        # filas que documentan un hueco (se descargan con el CSV, no se grafican)
        "huecos": [{k: v for k, v in r.items() if k not in PRIVADAS}
                   for r in datos["boletines"]["filas"] if r["estado_verificacion"] == "no_disponible"],
        "meses": meses,
        "por_mes": por_mes,
        "trimestres": [r for r in publicas["boletines"] if "-Q" in r["mes"]],
        "eventos": sorted(publicas["eventos_cortes"], key=lambda r: r["fecha_inicio"], reverse=True),
    }


def revisar_solo_verificado(datos, modelo):
    """Comprueba que nada que no sea 'verificado' llegue a las gráficas o listas."""
    errores = []
    for nombre, filas in modelo["publicas"].items():
        estado = {r["id"]: r["estado_verificacion"] for r in datos[nombre]["filas"]}
        errores += [f"{nombre} {r['id']}: se iba a publicar sin estar verificado"
                    for r in filas if estado.get(r["id"]) != "verificado"]
    return errores


def cobertura(modelo, cfg):
    """Resumen por indicador: cuántos meses o eventos tienen dato."""
    u, meses = cfg["umbrales"], modelo["meses"]

    def con_dato(*columnas):
        return [m for m in meses if all(modelo["por_mes"].get(m, {}).get(c) for c in columnas)]

    def juicio(n):
        return "SUFICIENTE" if n >= u["meses_suficiente"] else "PARCIAL" if n >= u["meses_parcial"] else "INSUFICIENTE"

    def lista(ms):
        return ", ".join(MESES[int(m[-2:]) - 1][:3] for m in ms) or "ninguno"

    filas = []
    for etiqueta, columnas in (("1a. Reportes de agua potable por mes", ["fugas_agua_potable"]),
                               ("1b. Reportes de drenaje y total por mes", ["reportes_drenaje", "total_reportes"]),
                               ("2.  % resuelto en 48 h", ["pct_resuelto_48h"]),
                               ("3.  Tipo de falla", ["fuga_banqueta_pct"])):
        hay = con_dato(*columnas)
        filas.append((etiqueta, juicio(len(hay)), f"{len(hay)} de {len(meses)} meses ({lista(hay)})"))
    n = len(modelo["eventos"])
    sin_numero = sum(1 for e in modelo["eventos"] if not e["num_colonias"])
    filas.append(("4.  Línea de tiempo de cortes", "SUFICIENTE" if n >= u["eventos_meta"] else "INSUFICIENTE",
                  f"{n} eventos (meta {u['eventos_meta']}); {sin_numero} sin número de colonias"))
    anios = [r for r in modelo["publicas"]["contexto_drenaje_rqp"] if r["tipo"] == "anual"]
    filas.append(("Contexto 2019-2025", "SUFICIENTE" if len(anios) == 7 else "PARCIAL",
                  f"{len(anios)} años; 2025 incompleto"))
    return filas


# ---------------------------------------------------------------- HTML

def liga(url, texto, descripcion):
    return (f'<a href="{escape(url)}" target="_blank" rel="noopener" title="{escape(descripcion)}" '
            f'aria-label="{escape(texto + ": " + descripcion)}">{escape(texto)}</a>')


def liga_boletin(r, texto=None):
    return liga(r["fuente_url"], texto or r["tipo_fuente"],
                f"{r['periodo_texto']}, {r['fuente_titulo']}")


def nombre_mes(mes, corto=False):
    nombre = MESES[int(mes[-2:]) - 1]
    return nombre[:3].capitalize() if corto else nombre.capitalize()


def leyenda(pares):
    return '<ul class="leyenda">' + "".join(
        f'<li><span class="marca" style="background:{color}"></span>{escape(texto)}</li>'
        for texto, color in pares) + "</ul>"


def notas(modelo, columnas, abiertas=False):
    """Notas públicas de los meses que tienen alguno de esos datos (las repetidas se juntan)."""
    grupos = {}
    for m in modelo["meses"]:
        r = modelo["por_mes"].get(m)
        if r and r["nota_publica"] and any(r[c] for c in columnas):
            grupos.setdefault(r["nota_publica"], []).append(nombre_mes(m))
    textos = "".join(f"<li><b>{', '.join(ms)}:</b> {escape(nota)}</li>" for nota, ms in grupos.items())
    estado = " open" if abiertas else ""
    return f'<details{estado}><summary>Notas de los datos</summary><ul class="chico">{textos}</ul></details>' if textos else ""


def seccion_reportes(modelo, cfg):
    colores = cfg["colores"]
    filas = []
    for m in modelo["meses"]:
        r = modelo["por_mes"].get(m)
        celdas = []
        for col in ("fugas_agua_potable", "reportes_drenaje", "total_reportes"):
            v = numero(r[col]) if r else None
            marca = ""
            if r and col == "total_reportes" and "total" in r["valores_calculados"].split(";"):
                marca = '<abbr title="Calculado a partir de las cifras publicadas">*</abbr>'
            celdas.append(f'<td class="falta">sin dato</td>' if v is None else f"<td>{miles(v)}{marca}</td>")
        fuente = liga_boletin(r) if r else "—"
        filas.append(f'<tr><th scope="row">{nombre_mes(m, True)}</th>{"".join(celdas)}<td>{fuente}</td></tr>')

    trimestre = ""
    for r in modelo["trimestres"]:
        total, listos = numero(r["fugas_agua_potable"]), numero(r["resueltos_48h"])
        barra = ""
        if total and listos is not None:
            barra = (f'<div class="medidor" role="img" aria-label="{miles(listos)} de {miles(total)} reportes '
                     f'resueltos en 48 horas o menos"><span style="width:{100 * listos / total:.2f}%;'
                     f'background:{colores["agua_potable"]}"></span></div>'
                     f'<p class="chico">La parte coloreada son los {miles(listos)} resueltos en 12 a 48 horas.</p>')
        trimestre += (f'<div class="trimestre"><h3>{escape(r["periodo_texto"].replace(" (trimestral)", ""))}: total del trimestre</h3>'
                      f'<p><span class="grande">{miles(total)}</span> reportes de fugas de agua potable</p>{barra}'
                      f'<p class="chico">No se suma con enero, febrero y marzo: es el mismo periodo. '
                      f'Fuente {liga_boletin(r)}.</p></div>')

    agua = [(numero(r["fugas_agua_potable"]), m) for m in modelo["meses"]
            if (r := modelo["por_mes"].get(m)) and r["fugas_agua_potable"]]
    resumen = ""
    if agua:
        menor, mayor = min(agua), max(agua)
        resumen = (f" En los {len(agua)} meses con dato, los reportes de agua potable van de {miles(menor[0])} "
                   f"({nombre_mes(menor[1]).lower()}) a {miles(mayor[0])} ({nombre_mes(mayor[1]).lower()}).")
    alt = "Barras horizontales con los reportes de agua potable y drenaje por mes en 2026." + resumen
    return f"""
<section id="reportes" aria-labelledby="t-reportes">
  <h2 id="t-reportes">Reportes atendidos por mes</h2>
  <p class="chico">Agua potable y drenaje sanitario, {cfg['anio']}.</p>
  {leyenda([("Agua potable", colores["agua_potable"]), ("Drenaje sanitario", colores["drenaje"])])}
  <div class="lienzo" style="height:520px"><canvas id="g-reportes" role="img" aria-label="{escape(alt)}">{escape(alt)}</canvas></div>
  {trimestre}
  <details class="tabla" open><summary>Tabla y fuentes por mes</summary>
    <div class="desliza"><table>
      <thead><tr><th scope="col">Mes</th><th scope="col">Agua potable</th><th scope="col">Drenaje</th><th scope="col">Total</th><th scope="col">Fuente</th></tr></thead>
      <tbody>{"".join(filas)}</tbody>
    </table></div>
    <p class="chico">* Calculado a partir de las cifras publicadas.</p>
  </details>
  {notas(modelo, ["fugas_agua_potable", "reportes_drenaje"], abiertas=True)}
</section>"""


def seccion_48h(modelo, cfg):
    alcance = {"fugas_agua_potable": "solo agua potable", "todos_los_reportes": "todos los reportes"}

    def ficha(titulo, r):
        if r and r["pct_resuelto_48h"]:
            return (f'<li class="ficha"><span class="mes">{escape(titulo)}</span>'
                    f'<span class="grande">{porcentaje(numero(r["pct_resuelto_48h"]))}</span>'
                    f'<span class="chico">{alcance[r["alcance_pct_48h"]]}</span>'
                    f'<span class="chico">fuente {liga_boletin(r)}</span></li>')
        return (f'<li class="ficha vacia"><span class="mes">{escape(titulo)}</span>'
                f'<span class="chico">{SIN_DATO}</span></li>')

    fichas = [ficha(nombre_mes(m), modelo["por_mes"].get(m)) for m in modelo["meses"]]
    fichas_t = [ficha("Enero a marzo", r) for r in modelo["trimestres"]]
    n = sum(1 for m in modelo["meses"] if modelo["por_mes"].get(m, {}).get("pct_resuelto_48h"))
    return f"""
<section id="resueltos" aria-labelledby="t-resueltos">
  <h2 id="t-resueltos">Reportes resueltos en 48 horas o menos</h2>
  <p class="chico">Porcentaje que publica AyD sobre su propia atención. Solo hay dato en {n} de {len(modelo['meses'])} meses,
  así que no alcanza para ver una tendencia.</p>
  <h3>Total del trimestre</h3>
  <ul class="fichas">{"".join(fichas_t)}</ul>
  <h3>Por mes</h3>
  <ul class="fichas">{"".join(fichas)}</ul>
  {notas(modelo, ["pct_resuelto_48h"])}
</section>"""


def seccion_fallas(modelo, cfg):
    colores = cfg["colores"]
    filas = []
    for m in modelo["meses"]:
        r = modelo["por_mes"].get(m)
        if not (r and r["fuga_banqueta_pct"]):
            filas.append(f'<li class="falla vacia"><b>{nombre_mes(m)}</b> <span class="chico">{SIN_DATO}</span></li>')
            continue
        partes = [(etiqueta, numero(r[col]), colores[clave]) for col, clave, etiqueta in FALLAS]
        barra = "".join(f'<span style="flex:{v} 1 0;background:{color}"></span>' for _, v, color in partes)
        texto = " · ".join(f"{e} {porcentaje(v)}" for e, v, _ in partes)
        calculado = " · porcentajes calculados" if "tipo_falla" in r["valores_calculados"].split(";") else ""
        filas.append(f'<li class="falla"><b>{nombre_mes(m)}</b> <span class="chico">fuente {liga_boletin(r)}{calculado}</span>'
                     f'<div class="apilada" aria-hidden="true">{barra}</div><span class="valores">{escape(texto)}</span></li>')
    return f"""
<section id="fallas" aria-labelledby="t-fallas">
  <h2 id="t-fallas">Tipo de falla en las fugas de agua potable</h2>
  <p class="chico">Distribución por tipo de falla en los meses en que se publicó.</p>
  {leyenda([(etiqueta, colores[clave]) for _, clave, etiqueta in FALLAS])}
  <ul class="fallas">{"".join(filas)}</ul>
  {notas(modelo, ["fuga_banqueta_pct"])}
</section>"""


def origen(url):
    """Los sitios de Agua y Drenaje y del Gobierno de NL son fuente oficial; el resto, prensa."""
    return "oficial" if urlsplit(url).netloc.endswith(("sadm.gob.mx", "nl.gob.mx")) else "prensa"


def enumerar(palabras, ultimo=" y "):
    return palabras[0] if len(palabras) == 1 else ", ".join(palabras[:-1]) + ultimo + palabras[-1]


def huecos_actuales(modelo):
    """Limitaciones que salen de los datos, para que no queden viejas al actualizar."""
    def hay(mes, columna):
        return bool(modelo["por_mes"].get(mes, {}).get(columna))

    sin_boletin = [nombre_mes(m).lower() for m in modelo["meses"] if not any(hay(m, c) for c in CIFRAS)]
    solo_agua = [nombre_mes(m).lower() for m in modelo["meses"]
                 if hay(m, "fugas_agua_potable") and not hay(m, "reportes_drenaje")]
    textos = []
    if sin_boletin:
        textos.append(f"A la fecha de corte no localizamos boletín de {enumerar(sin_boletin, ' ni ')}.")
    if solo_agua:
        textos.append(f"En {enumerar(solo_agua)} solo hay cifra mensual de fugas de agua potable.")
    return textos


def municipios_de(evento):
    """Nombres sin aclaraciones: 'Escobedo (parte)' -> 'Escobedo'."""
    return [re.sub(r"\s*\(.*?\)", "", m).strip() for m in evento["municipios"].split(";") if m.strip()]


def seccion_cortes(modelo, cfg):
    eventos = modelo["eventos"]
    municipios = sorted({m for e in eventos for m in municipios_de(e)})
    opciones = "".join(f'<option value="{escape(m)}">{escape(m)}</option>' for m in municipios)
    items = []
    for e in eventos:
        fecha = fecha_larga(e["fecha_inicio"])
        if e["fecha_fin"] and e["fecha_fin"] != e["fecha_inicio"]:
            fecha += f" (fin previsto: {fecha_larga(e['fecha_fin'])})"
        if e["num_colonias"]:
            prefijo = "al menos " if e["num_colonias_precision"] == "minimo" else ""
            colonias = f"{prefijo}{miles(int(e['num_colonias']))} colonias"
        else:
            colonias = f"número de colonias: {SIN_DATO}"
        fuentes = [f'{liga(url, titulo, "fuente " + origen(url))} ({origen(url)})'
                   for url, titulo in ((e["fuente_url"], e["fuente_titulo"]), (e["fuente2_url"], e["fuente2_titulo"])) if url]
        lista = (f'<details><summary>Colonias publicadas</summary><p class="chico">{escape(e["colonias_lista"])}</p></details>'
                 if e["colonias_lista"] else "")
        nota = f'<p class="chico">{escape(e["nota_publica"])}</p>' if e["nota_publica"] else ""
        items.append(f"""
    <li class="evento" data-municipios="{escape('|'.join(municipios_de(e)))}">
      <p class="fecha"><time datetime="{e['fecha_inicio']}">{fecha}</time> <span class="etiqueta">{TIPOS_EVENTO[e['tipo']]}</span></p>
      <p><b>{escape(e['municipios'].replace(';', ','))}</b> · {colonias}</p>
      <p>{escape(e['causa'])}</p>{nota}{lista}
      <p class="chico">Fuentes: {" · ".join(fuentes)}</p>
    </li>""")
    return f"""
<section id="cortes" aria-labelledby="t-cortes">
  <h2 id="t-cortes">Cortes y falta de agua en {cfg['anio']}</h2>
  <p class="chico">Muestra de avisos y notas documentadas, del más reciente al más antiguo. No es un censo.</p>
  <p class="filtro"><label for="filtro-municipio">Municipio</label>
    <select id="filtro-municipio"><option value="">Todos los municipios</option>{opciones}</select></p>
  <p class="chico" id="conteo" role="status">Mostrando {len(items)} de {len(items)} eventos registrados</p>
  <ol class="linea" id="linea">{"".join(items)}
  </ol>
</section>"""


def seccion_contexto(modelo, cfg):
    filas = modelo["publicas"]["contexto_drenaje_rqp"]
    if not filas:
        return ""
    anual = [r for r in filas if r["tipo"] == "anual"]
    fuente = anual[0]
    tabla = "".join(f'<tr><th scope="row">{escape(r["periodo_texto"])}</th><td>{miles(int(r["fugas_aguas_negras"]))}</td></tr>'
                    for r in anual)
    total = "".join(f'<tr class="total"><th scope="row">Total {escape(r["periodo_texto"])}</th><td>{miles(int(r["fugas_aguas_negras"]))}</td></tr>'
                    for r in filas if r["tipo"] == "total")
    municipios = "".join(f'<tr><th scope="row">{escape(r["municipio"])}</th><td>{miles(int(r["fugas_aguas_negras"]))}</td></tr>'
                         for r in filas if r["tipo"] == "municipio_acumulado")
    enlace = liga(fuente["fuente_url"], "Redes Quinto Poder IDEA", fuente["fuente_titulo"] + " (PDF)")
    alt = "Barras con las fugas de aguas negras reportadas por año: " + "; ".join(
        f"{r['periodo_texto']}, {miles(int(r['fugas_aguas_negras']))}" for r in anual) + "."
    return f"""
<section id="contexto" class="contexto" aria-labelledby="t-contexto">
  <p class="etiqueta">Anterior a {cfg['anio']} · solo drenaje · 2025 incompleto</p>
  <h2 id="t-contexto">Contexto histórico: fugas de aguas negras 2019–2025</h2>
  <p class="chico">Fuente: {enlace}, con datos de {escape(fuente['dato_original'])}.
  Publicado el {fecha_larga(fuente['fecha_publicacion'])}. 2025 llega solo a inicios de agosto (barra sin relleno).
  Es otra fuente y otra definición: no se compara con las cifras de {cfg['anio']}.</p>
  <div class="lienzo" style="height:300px"><canvas id="g-contexto" role="img" aria-label="{escape(alt)}">{escape(alt)}</canvas></div>
  <details class="tabla"><summary>Tabla por año</summary>
    <table><thead><tr><th scope="col">Periodo</th><th scope="col">Reportes de fugas de aguas negras</th></tr></thead>
    <tbody>{tabla}{total}</tbody></table></details>
  <details class="tabla"><summary>Acumulado por municipio (9 que la fuente detalla)</summary>
    <table><thead><tr><th scope="col">Municipio</th><th scope="col">2019 a inicios de agosto 2025</th></tr></thead>
    <tbody>{municipios}</tbody></table>
    <p class="chico">Sin ajustar por población ni por tamaño de la red.</p></details>
</section>"""


def descarga_csv(nombre, campos, filas):
    texto = io.StringIO()
    w = csv.DictWriter(texto, fieldnames=campos, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(filas)
    # la marca BOM hace que Excel respete los acentos
    return (f'<a class="boton" download="{nombre}.csv" href="data:text/csv;charset=utf-8,'
            f'{quote(chr(0xFEFF) + texto.getvalue())}">{nombre}.csv</a>')


def datos_graficas(modelo, cfg):
    def serie(col):
        return [numero(modelo["por_mes"].get(m, {}).get(col, "")) for m in modelo["meses"]]

    anual = [r for r in modelo["publicas"]["contexto_drenaje_rqp"] if r["tipo"] == "anual"]
    incompleto = ["inicios" in r["periodo_texto"] for r in anual]
    return {
        "colores": cfg["colores"],
        "meses": [nombre_mes(m, True) for m in modelo["meses"]],
        "agua": serie("fugas_agua_potable"),
        "drenaje": serie("reportes_drenaje"),
        "contexto": {"anios": [r["anio"] + (" (parcial)" if p else "") for r, p in zip(anual, incompleto)],
                     "valores": [int(r["fugas_aguas_negras"]) for r in anual], "incompleto": incompleto},
        # filas publicadas completas, para quien quiera reutilizarlas
        "filas": modelo["publicas"],
    }


def huella(modelo, cfg):
    """Cambia si cambian los datos publicados o la configuración."""
    contenido = json.dumps([modelo["publicas"], modelo["huecos"], cfg], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256((contenido + Path(__file__).read_text(encoding="utf-8")).encode()).hexdigest()[:16]


CSS = """
:root{color-scheme:light;--acento:#0e3d7e;--texto:#1a1a1a;--suave:#555;--linea:#d9d9d6;--fondo:#f6f6f4;--tarjeta:#fff;--liga:#1559a8}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--fondo);color:var(--texto);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header,main,footer{max-width:760px;margin:0 auto;padding:16px}
h1{font-size:1.6rem;line-height:1.2;margin:8px 0}
h2{font-size:1.25rem;line-height:1.3;margin:0 0 4px}
h3{font-size:1rem;margin:16px 0 8px}
section{background:var(--tarjeta);border:1px solid var(--linea);border-top:4px solid var(--acento);border-radius:12px;padding:16px;margin-bottom:16px}
a{color:var(--liga);overflow-wrap:anywhere}
:focus-visible{outline:3px solid var(--liga);outline-offset:2px}
.aviso{border:2px solid var(--texto);border-radius:8px;padding:8px 12px;font-weight:600;background:#fff}
.chico{font-size:.875rem;color:var(--suave);margin:4px 0}
.grande{font-size:1.75rem;font-weight:700;line-height:1.2}
.etiqueta{display:inline-block;border:1px solid var(--suave);border-radius:99px;padding:0 10px;font-size:.8rem;color:var(--suave);font-weight:600;margin:0}
nav ul{display:flex;flex-wrap:wrap;gap:8px;list-style:none;padding:0}
nav a{display:block;border:1px solid var(--linea);border-radius:99px;padding:8px 14px;background:#fff;text-decoration:none}
.leyenda{display:flex;flex-wrap:wrap;gap:4px 16px;list-style:none;padding:0;margin:8px 0;font-size:.875rem}
.marca{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.lienzo{position:relative;width:100%}
summary{cursor:pointer;padding:10px 0;font-weight:600}
.desliza{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.875rem;font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid var(--linea);padding:6px 4px;text-align:right;vertical-align:top}
th:first-child{text-align:left}
td.falta{color:var(--suave);font-size:.8rem}
tr.total th,tr.total td{font-weight:700}
.trimestre{border:1px solid var(--linea);border-radius:8px;padding:0 12px 8px;margin:16px 0}
.trimestre p{margin:4px 0}
.medidor{height:10px;border-radius:99px;background:#d6e4f5;overflow:hidden}
.medidor span{display:block;height:100%}
.fichas{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px;list-style:none;padding:0;margin:0}
.ficha{display:flex;flex-direction:column;border:1px solid var(--linea);border-radius:8px;padding:8px}
.ficha.vacia{border-style:dashed}
.mes{font-weight:600;font-size:.9rem}
.fallas{list-style:none;padding:0;margin:0}
.falla{padding:8px 0;border-bottom:1px solid var(--linea)}
.apilada{display:flex;gap:2px;height:16px;margin:4px 0;border-radius:4px;overflow:hidden}
.valores{font-size:.875rem;font-variant-numeric:tabular-nums}
.filtro label{display:block;font-weight:600}
select{font:inherit;padding:10px;width:100%;max-width:320px;border:1px solid var(--suave);border-radius:8px;background:#fff;color:var(--texto)}
.linea{list-style:none;padding:0 0 0 16px;margin:0 0 0 6px;border-left:2px solid var(--linea)}
.evento{position:relative;padding:0 0 20px}
.evento::before{content:"";position:absolute;left:-23px;top:6px;width:12px;height:12px;border-radius:50%;background:var(--suave);border:2px solid #fff}
.evento p{margin:4px 0}
.fecha{font-weight:700}
.contexto{border-style:dashed;border-width:2px;border-top-color:var(--suave)}
.boton{display:inline-block;border:1px solid var(--liga);border-radius:8px;padding:10px 14px;margin:0 8px 8px 0;background:#fff}
footer{color:var(--suave);font-size:.875rem;padding-bottom:40px}
header.banda{max-width:none;padding:0;background:var(--acento);color:#fff}
.interior{max-width:760px;margin:0 auto;padding:16px 16px 20px}
.banda .aviso{border-color:#fff;color:var(--texto)}
.banda h1{font-size:1.9rem;line-height:1.12;font-weight:800;letter-spacing:-.01em;margin:14px 0 6px}
.banda .subtitulo{color:#e6f0fc;font-size:1.05rem;margin:0 0 4px}
.banda .version{color:#cce3fd;margin:4px 0 12px}
.banda nav ul{margin:0}
.banda nav a{border-color:#cce3fd}
section.cifras{background:none;border:0;border-radius:0;padding:0}
.oculto{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.tarjetas{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;list-style:none;padding:0;margin:0}
.tarjetas a{display:flex;flex-direction:column;gap:2px;height:100%;background:#fff;border:1px solid var(--linea);border-top:4px solid var(--acento);border-radius:10px;padding:12px;text-decoration:none;color:var(--texto)}
.etq{font-size:.82rem;font-weight:600;color:var(--suave)}
.val{font-size:1.9rem;font-weight:800;line-height:1.1;color:var(--acento)}
.sub{font-size:.8rem;color:var(--suave)}
ol.leer{list-style:none;counter-reset:paso;padding:0;margin:8px 0 0}
ol.leer li{counter-increment:paso;position:relative;padding-left:36px;margin-bottom:10px}
ol.leer li::before{content:counter(paso);position:absolute;left:0;top:1px;width:24px;height:24px;border-radius:50%;background:var(--acento);color:#fff;font-weight:700;font-size:.85rem;display:flex;align-items:center;justify-content:center}
@media (min-width:640px){.tarjetas{grid-template-columns:repeat(4,1fr)}}
"""

JS = """
(function () {
  const D = JSON.parse(document.getElementById('datos').textContent);
  const fmt = n => n.toLocaleString('es-MX');

  // Filtro por municipio de la línea de tiempo
  const filtro = document.getElementById('filtro-municipio');
  if (filtro) {
    const eventos = [...document.querySelectorAll('#linea .evento')];
    const aplicar = () => {
      let n = 0;
      eventos.forEach(li => {
        const ver = !filtro.value || li.dataset.municipios.split('|').includes(filtro.value);
        li.hidden = !ver;
        if (ver) n++;
      });
      document.getElementById('conteo').textContent = 'Mostrando ' + n + ' de ' + eventos.length + ' eventos registrados';
    };
    filtro.addEventListener('change', aplicar);
    aplicar();
  }

  // Si la librería de gráficas no carga, quedan las tablas
  if (!window.Chart) {
    document.querySelectorAll('.lienzo').forEach(d => {
      d.style.height = 'auto';
      d.textContent = 'No se pudo cargar la gráfica. Las cifras están en la tabla.';
    });
    document.querySelectorAll('details.tabla').forEach(d => d.open = true);
    return;
  }
  Chart.defaults.font.family = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
  Chart.defaults.color = '#555';

  // Escribe el valor al final de cada barra y "sin dato" donde no hay cifra
  const valores = {
    id: 'valores',
    afterDatasetsDraw(g) {
      const ctx = g.ctx, cero = g.scales.x.getPixelForValue(0);
      ctx.save();
      ctx.textBaseline = 'middle';
      ctx.font = '12px system-ui, -apple-system, sans-serif';
      g.data.labels.forEach((_, i) => {
        const todoVacio = g.data.datasets.every(s => s.data[i] === null);
        if (todoVacio) {
          ctx.fillStyle = '#555';
          ctx.fillText('sin dato publicado', cero + 6, g.scales.y.getPixelForValue(i));
          return;
        }
        g.data.datasets.forEach((s, d) => {
          const barra = g.getDatasetMeta(d).data[i];
          if (s.data[i] === null) {
            ctx.fillStyle = '#555';
            ctx.fillText('sin dato publicado', cero + 6, barra.y);
          } else {
            ctx.fillStyle = '#1a1a1a';
            ctx.fillText(fmt(s.data[i]), barra.x + 4, barra.y);
          }
        });
      });
      ctx.restore();
    }
  };

  const barras = (id, labels, datasets) => {
    const lienzo = document.getElementById(id);
    if (!lienzo) return;
    new Chart(lienzo, {
      type: 'bar',
      data: { labels, datasets },
      plugins: [valores],
      options: {
        indexAxis: 'y', responsive: true, maintainAspectRatio: false, animation: false,
        layout: { padding: { right: 12 } },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: c => c.dataset.label + ': ' + (c.raw === null ? 'sin dato publicado' : fmt(c.raw)) } }
        },
        scales: {
          x: { beginAtZero: true, grace: '18%', grid: { color: '#e8e8e5' }, border: { display: false },
               ticks: { maxTicksLimit: 4, maxRotation: 0, callback: v => fmt(v) } },
          y: { grid: { display: false } }
        }
      }
    });
  };

  const serie = (label, data, color) => ({ label, data, backgroundColor: color, borderRadius: 4,
                                           categoryPercentage: 0.82, barPercentage: 0.9 });
  barras('g-reportes', D.meses, [
    serie('Agua potable', D.agua, D.colores.agua_potable),
    serie('Drenaje sanitario', D.drenaje, D.colores.drenaje)
  ]);

  const gris = D.colores.contexto;
  barras('g-contexto', D.contexto.anios, [{
    label: 'Fugas de aguas negras', data: D.contexto.valores, borderRadius: 4, categoryPercentage: 0.8, barPercentage: 0.9,
    backgroundColor: D.contexto.incompleto.map(p => p ? '#fff' : gris),
    borderColor: gris, borderWidth: D.contexto.incompleto.map(p => p ? 2 : 0)
  }]);
})();
"""


def cifras_clave(modelo, cfg):
    """Cuatro cifras de un vistazo, calculadas de las mismas filas verificadas que el resto del tablero."""
    por_mes, meses = modelo["por_mes"], modelo["meses"]
    fichas = []
    con_total = [m for m in meses if por_mes.get(m, {}).get("total_reportes")]
    if con_total:
        r = por_mes[con_total[-1]]
        fichas.append((f"Reportes en {nombre_mes(con_total[-1]).lower()}", miles(numero(r["total_reportes"])),
                       f"agua potable y drenaje · fuente {r['tipo_fuente']}", "reportes"))
    fichas.append(("Cortes y fallas documentados", miles(len(modelo["eventos"])), "una muestra, no un censo", "cortes"))
    pcts = [(m, numero(por_mes[m]["pct_resuelto_48h"])) for m in meses if por_mes.get(m, {}).get("pct_resuelto_48h")]
    if pcts:
        valores = {v for _, v in pcts}
        valor = porcentaje(valores.pop()) if len(valores) == 1 else f"{porcentaje(min(valores))} a {porcentaje(max(valores))}"
        fichas.append(("Resueltos en 48 horas", valor,
                       f"según AyD en {enumerar([nombre_mes(m).lower() for m, _ in pcts])}; solo {len(pcts)} de {len(meses)} meses con dato", "resueltos"))
    sin = [nombre_mes(m).lower() for m in meses if not any(por_mes.get(m, {}).get(c) for c in CIFRAS)]
    fichas.append(("Meses sin boletín localizado", str(len(sin)), enumerar(sin) if sin else "ninguno", "reportes"))
    tarjetas = "".join(f'<li><a href="#{ancla}"><span class="etq">{escape(e)}</span><span class="val">{escape(v)}</span>'
                       f'<span class="sub">{escape(s)}</span></a></li>' for e, v, s, ancla in fichas)
    return (f'<section class="cifras" aria-labelledby="t-cifras"><h2 id="t-cifras" class="oculto">Cifras clave</h2>'
            f'<ul class="tarjetas">{tarjetas}</ul></section>')


def renderizar(modelo, cfg, hoy):
    activos = cfg["indicadores"]
    secciones = [("reportes_por_mes", "reportes", "Reportes", seccion_reportes),
                 ("resueltos_48h", "resueltos", "48 horas", seccion_48h),
                 ("tipo_de_falla", "fallas", "Tipo de falla", seccion_fallas),
                 ("linea_de_cortes", "cortes", "Cortes", seccion_cortes),
                 ("contexto_historico", "contexto", "Historia", seccion_contexto)]
    cuerpo = "".join(f(modelo, cfg) for clave, _, _, f in secciones if activos.get(clave))
    menu = "".join(f'<li><a href="#{ancla}">{texto}</a></li>' for clave, ancla, texto, _ in secciones if activos.get(clave))
    descargas = "".join([
        descarga_csv("boletines", modelo["campos"]["boletines"],
                     sorted(modelo["publicas"]["boletines"] + modelo["huecos"], key=lambda r: r["mes"])),
        descarga_csv("eventos_cortes", modelo["campos"]["eventos_cortes"], modelo["publicas"]["eventos_cortes"]),
        descarga_csv("contexto_drenaje_rqp", modelo["campos"]["contexto_drenaje_rqp"],
                     modelo["publicas"]["contexto_drenaje_rqp"]),
    ])
    como_leer = "".join(f"<li>{escape(t)}</li>" for t in cfg["como_leer"])
    cifras = cifras_clave(modelo, cfg)
    limitaciones = "".join(f"<li>{escape(t)}</li>" for t in huecos_actuales(modelo) + cfg["limitaciones"])
    contacto = ""
    if cfg.get("contacto_texto") and es_url(cfg.get("contacto_url")):
        contacto = f'<p>Contacto del proyecto: {liga(cfg["contacto_url"], cfg["contacto_texto"], "cuenta del proyecto")}</p>'
    # "<\/" evita que un texto de los datos cierre la etiqueta <script>
    datos_json = json.dumps(datos_graficas(modelo, cfg), ensure_ascii=False).replace("</", "<\\/")
    version = f"Versión {escape(str(cfg['version']))} · Datos con corte al {fecha_larga(cfg['fecha_corte'])}"
    return f"""<!DOCTYPE html>
<html lang="es-MX">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{escape(cfg['subtitulo'])}. {AVISO}.">
<meta name="huella-datos" content="{huella(modelo, cfg)}">
<link rel="icon" href="data:,">
<title>{escape(cfg['titulo'])}</title>
<style>{CSS}</style>
</head>
<body>
<header class="banda"><div class="interior">
  <p class="aviso">{AVISO}</p>
  <h1>{escape(cfg['titulo'])}</h1>
  <p class="subtitulo">{escape(cfg['subtitulo'])}.</p>
  <p class="chico version">{version}</p>
  <nav aria-label="Secciones"><ul>{menu}</ul></nav>
</div></header>
<main>
{cifras}
<section aria-labelledby="t-leer">
  <h2 id="t-leer">Cómo leer</h2>
  <ol class="leer">{como_leer}</ol>
</section>
{cuerpo}
<section aria-labelledby="t-limites">
  <h2 id="t-limites">Limitaciones</h2>
  <ul>{limitaciones}</ul>
</section>
<section aria-labelledby="t-descargas">
  <h2 id="t-descargas">Descargar los datos</h2>
  <p class="chico">Archivos CSV con las filas verificadas y la liga a cada fuente. Los meses sin boletín aparecen vacíos.</p>
  <p>{descargas}</p>
</section>
</main>
<footer>
  <p>{AVISO}.</p>
  <p>{version} · Página generada el {fecha_larga(hoy.isoformat())}</p>
  {contacto}
  <p><b>{HASHTAG}</b></p>
</footer>
<script type="application/json" id="datos">{datos_json}</script>
<script src="{escape(cfg['chartjs']['url'])}" integrity="{escape(cfg['chartjs']['integridad'])}" crossorigin="anonymous"></script>
<script>{JS}</script>
</body>
</html>
"""


# ---------------------------------------------------------------- principal

def main():
    p = argparse.ArgumentParser(description="Genera el tablero ciudadano del agua.")
    p.add_argument("--check", action="store_true", help="solo validar; no escribe archivos")
    p.add_argument("--datos", help="carpeta de CSV (por defecto, la de config.yaml)")
    args = p.parse_args()

    cfg = leer_config()
    # data/ está junto a build.py en el repositorio publicado, o un nivel arriba en el proyecto
    carpeta = Path(args.datos) if args.datos else (BASE / "data" if (BASE / "data").is_dir() else BASE.parent / "data")
    datos = leer_datos(carpeta)
    errores, avisos = validar(datos, cfg)
    modelo = None
    if not errores:
        modelo = preparar(datos, cfg)
        errores = revisar_solo_verificado(datos, modelo)

    print("Filas por archivo:")
    for nombre, tabla in datos.items():
        cuenta = {e: sum(r.get("estado_verificacion") == e for r in tabla["filas"]) for e in sorted(ESTADOS)}
        print(f"  {nombre:22} " + ", ".join(f"{k}: {v}" for k, v in cuenta.items()))
    for a in avisos:
        print("AVISO ", a)
    if errores:
        for e in errores:
            print("ERROR ", e)
        print(f"\n{len(errores)} error(es). No se generó el tablero.")
        return 1

    print("\nCobertura por indicador:")
    for etiqueta, juicio, detalle in cobertura(modelo, cfg):
        print(f"  {etiqueta:42} {juicio:13} {detalle}")

    if args.check:
        if SALIDA.exists() and huella(modelo, cfg) not in SALIDA.read_text(encoding="utf-8"):
            print("\nAVISO  public/index.html está desactualizado: corre 'python build.py'")
        print("\n0 errores: esquema, URL por fila, fechas, sumas y solo 'verificado' publicado.")
        return 0

    SALIDA.parent.mkdir(exist_ok=True)
    SALIDA.write_text(renderizar(modelo, cfg, dt.date.today()), encoding="utf-8")
    print(f"\n0 errores. Tablero generado: {SALIDA} ({SALIDA.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
