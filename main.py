from collections import Counter
from fastapi import FastAPI, Depends, HTTPException, Header, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse, Response
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import text, inspect, func, or_, String
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel, Field
from datetime import datetime, date, timedelta, timezone
from openpyxl import Workbook
import os
import re, bisect, io, time, hmac, math
from types import SimpleNamespace

from database import get_db, engine, Base
import models
from config_extra import TIPOS_EGRESO, NEGOCIO, DIAS_CERRADO
import auth
import pwa

Base.metadata.create_all(engine)

# mini-migracion: agrega columnas nuevas si faltan (no rompe datos existentes).
# Funciona en SQLite y PostgreSQL: el ALTER TABLE ... ADD COLUMN es compatible con ambos.
def migrar():
    insp = inspect(engine)
    # Rastro de anulaciones. Sin esto, anular le cambia el numero a un dia ya
    # cerrado y no queda forma de saber quien lo hizo ni por que.
    for tabla, columnas in (
        ("pagos", [("anulado", "BOOLEAN DEFAULT FALSE"), ("anulado_por", "VARCHAR"),
                   ("anulado_motivo", "VARCHAR"), ("anulado_en", "TIMESTAMP"),
                   ("usuario", "VARCHAR")]),
        ("egresos", [("anulado", "BOOLEAN DEFAULT FALSE"), ("anulado_por", "VARCHAR"),
                     ("anulado_motivo", "VARCHAR"), ("anulado_en", "TIMESTAMP")]),
        ("comprobantes", [("anulado_por", "VARCHAR"), ("anulado_motivo", "VARCHAR"),
                          ("anulado_en", "TIMESTAMP")]),
        ("senas", [("anulado_por", "VARCHAR"), ("anulado_motivo", "VARCHAR"),
                   ("anulado_en", "TIMESTAMP")]),
        # La que frena el cobro repetido cuando se pierde la respuesta.
        ("comprobantes", [("clave", "VARCHAR")]),
        ("pagos", [("clave", "VARCHAR")]),
        ("items", [("duracion_min", "INTEGER")]),
        ("liquidaciones", [("descuentos", "INTEGER"), ("egreso2_id", "INTEGER"),
                           ("total_fijo", "INTEGER"), ("hasta_original", "VARCHAR"),
                           ("corregido_por", "VARCHAR"), ("corregido_motivo", "VARCHAR"),
                           ("corregido_en", "TIMESTAMP")]),
        ("empleados", [("fijo_semanal", "INTEGER"), ("fijo_desde", "VARCHAR")]),
        ("horas_trabajadas", [("desde", "VARCHAR"), ("hasta", "VARCHAR"),
                              ("desde2", "VARCHAR"), ("hasta2", "VARCHAR"),
                              ("falta", "BOOLEAN DEFAULT FALSE"),
                              ("desde3", "VARCHAR"), ("hasta3", "VARCHAR"),
                              ("desde4", "VARCHAR"), ("hasta4", "VARCHAR")]),
    ):
        existentes = [c["name"] for c in insp.get_columns(tabla)]
        for col, tipo in columnas:
            if col not in existentes:
                with engine.begin() as con:
                    con.execute(text(f"ALTER TABLE {tabla} ADD COLUMN {col} {tipo}"))
    # El mismo nombre que le pone create_all() a una base nueva.
    for tabla in ("comprobantes", "pagos"):
        with engine.begin() as con:
            con.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS ix_{tabla}_clave ON {tabla} (clave)"))

    icols = [c["name"] for c in insp.get_columns("items")]
    if "stock_minimo" not in icols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE items ADD COLUMN stock_minimo INTEGER DEFAULT 0"))
    vcols = [c["name"] for c in insp.get_columns("ventas")]
    if "alias" not in vcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE ventas ADD COLUMN alias VARCHAR"))
    if "cliente" not in vcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE ventas ADD COLUMN cliente VARCHAR"))
    if "peluquero" not in vcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE ventas ADD COLUMN peluquero VARCHAR"))
    lcols = [c["name"] for c in insp.get_columns("comprobante_lineas")]
    if "precio_efectivo" not in lcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobante_lineas ADD COLUMN precio_efectivo INTEGER"))
    if "ajuste_pct" not in lcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobante_lineas ADD COLUMN ajuste_pct INTEGER DEFAULT 0"))
    if "ajuste_nombre" not in lcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobante_lineas ADD COLUMN ajuste_nombre VARCHAR"))
    if "ajuste_monto" not in lcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobante_lineas ADD COLUMN ajuste_monto INTEGER DEFAULT 0"))
    if "es_depilacion" not in lcols:
        # La foto de lo ya facturado se saca de la marca del ítem de HOY, una sola
        # vez: si la columna ya existía, esto no corre.
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobante_lineas ADD COLUMN es_depilacion BOOLEAN DEFAULT FALSE"))
            con.execute(text("UPDATE comprobante_lineas SET es_depilacion = COALESCE("
                             "(SELECT items.es_depilacion FROM items WHERE items.id = comprobante_lineas.item_id), FALSE)"))
    acols = [c["name"] for c in insp.get_columns("ajustes_item")]
    if "monto" not in acols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE ajustes_item ADD COLUMN monto INTEGER DEFAULT 0"))
    pcols = [c["name"] for c in insp.get_columns("pagos")]
    if "saldado" not in pcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE pagos ADD COLUMN saldado INTEGER"))
    ccols = [c["name"] for c in insp.get_columns("comprobantes")]
    if "forma_pago" not in ccols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobantes ADD COLUMN forma_pago VARCHAR"))
    if "cargado" not in ccols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobantes ADD COLUMN cargado TIMESTAMP"))
            # En los que ya existen, se cargó el mismo día que se hizo: sin esto
            # todos los comprobantes viejos parecerían "anotados después".
            con.execute(text("UPDATE comprobantes SET cargado = fecha WHERE cargado IS NULL"))
    ecols = [c["name"] for c in insp.get_columns("egresos")]
    # En SQLite sacarle el NOT NULL a linea_id es rehacer la tabla, así que se la
    # borra y create_all la crea bien. El guard de filas la deja intacta si
    # alguna vez tuviera datos.
    if insp.has_table("trabajos_comision"):
        tcols = [c["name"] for c in insp.get_columns("trabajos_comision")]
        if "item_id" not in tcols:
            with engine.begin() as con:
                filas = con.execute(text("SELECT COUNT(*) FROM trabajos_comision")).scalar()
                if not filas:
                    con.execute(text("DROP TABLE trabajos_comision"))
                else:
                    print("Aviso: trabajos_comision tiene datos y forma vieja; no se tocó.")
    if insp.has_table("empleados"):
        emcols = [c["name"] for c in insp.get_columns("empleados")]
        if "pin_hash" not in emcols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE empleados ADD COLUMN pin_salt VARCHAR"))
                con.execute(text("ALTER TABLE empleados ADD COLUMN pin_hash VARCHAR"))
        if "valor_hora" not in emcols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE empleados ADD COLUMN valor_hora INTEGER"))
        if "codigo" not in emcols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE empleados ADD COLUMN codigo VARCHAR"))
        if "cobra_sueldo" not in emcols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE empleados ADD COLUMN cobra_sueldo BOOLEAN"))
    if insp.has_table("horarios_empleado"):
        hcols = [c["name"] for c in insp.get_columns("horarios_empleado")]
        # Una fila con semana del mes valdría para TODOS los lunes, que es lo
        # contrario de lo que se cargó. Con marca en config para que corra una
        # sola vez: si no, cada reinicio borra un lunes recién cargado a mano.
        if "semana_del_mes" in hcols:
            with engine.begin() as con:
                ya = con.execute(text("SELECT 1 FROM config WHERE clave = :k"),
                                 {"k": "limpie_horarios_mensuales"}).first()
                if not ya:
                    con.execute(text("DELETE FROM horarios_empleado WHERE semana_del_mes IS NOT NULL"))
                    con.execute(text("INSERT INTO config (clave, valor) VALUES (:k, :v)"),
                                {"k": "limpie_horarios_mensuales", "v": "1"})
    if insp.has_table("senas"):
        scols = [c["name"] for c in insp.get_columns("senas")]
        if "numero" not in scols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE senas ADD COLUMN numero INTEGER"))
                # Las que ya estaban se numeran por orden de id, una sola vez.
                for i, (sid,) in enumerate(con.execute(text("SELECT id FROM senas ORDER BY id")), 1):
                    con.execute(text("UPDATE senas SET numero = :n WHERE id = :i"), {"n": i, "i": sid})
    if insp.has_table("pagos"):
        pcols = [c["name"] for c in insp.get_columns("pagos")]
        if "sena_id" not in pcols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE pagos ADD COLUMN sena_id INTEGER"))
    if insp.has_table("turnos"):
        tucols = [c["name"] for c in insp.get_columns("turnos")]
        if "duracion_min" not in tucols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE turnos ADD COLUMN duracion_min INTEGER"))
                # Los turnos viejos son un punto en el día. 30 minutos es el turno
                # más corto del local: es la suposición que menos horario tapa de
                # más en la grilla, y cada uno se corrige abriéndolo.
                con.execute(text("UPDATE turnos SET duracion_min = 30 WHERE duracion_min IS NULL"))
    if insp.has_table("liquidaciones"):
        licols = [c["name"] for c in insp.get_columns("liquidaciones")]
        if "egreso_id" not in licols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE liquidaciones ADD COLUMN egreso_id INTEGER"))
        for col, tipo in (("depilacion", "BOOLEAN"), ("recaudado", "INTEGER"), ("gastos", "INTEGER")):
            if col not in licols:
                with engine.begin() as con:
                    con.execute(text(f"ALTER TABLE liquidaciones ADD COLUMN {col} {tipo}"))
        if "parcial" not in licols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE liquidaciones ADD COLUMN parcial BOOLEAN DEFAULT FALSE"))
                con.execute(text("UPDATE liquidaciones SET parcial = FALSE WHERE parcial IS NULL"))
    if "comision_pct" not in icols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE items ADD COLUMN comision_pct INTEGER"))
    if "es_comision" not in icols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE items ADD COLUMN es_comision BOOLEAN DEFAULT FALSE"))
            con.execute(text("UPDATE items SET es_comision = FALSE WHERE es_comision IS NULL"))
    if "depilacion" not in ccols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobantes ADD COLUMN depilacion BOOLEAN DEFAULT FALSE"))
            con.execute(text("UPDATE comprobantes SET depilacion = FALSE WHERE depilacion IS NULL"))
    if "es_depilacion" not in icols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE items ADD COLUMN es_depilacion BOOLEAN DEFAULT FALSE"))
            con.execute(text("UPDATE items SET es_depilacion = FALSE WHERE es_depilacion IS NULL"))
    if "numero" not in ecols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE egresos ADD COLUMN numero INTEGER"))
            # Los egresos que ya estaban se numeran por orden de carga, una sola
            # vez. Va acá y no con una marca en config porque la condición ya es
            # la marca: si la columna existía, esto no corre.
            filas = con.execute(text("SELECT id FROM egresos ORDER BY fecha, id")).fetchall()
            for n, (eid,) in enumerate(filas, start=1):
                con.execute(text("UPDATE egresos SET numero = :n WHERE id = :i"), {"n": n, "i": eid})
    if "privado" not in ecols:
        with engine.begin() as con:
            # FALSE y no 0: PostgreSQL no acepta un entero como default de un
            # boolean, y SQLite entiende la palabra igual desde hace años.
            con.execute(text("ALTER TABLE egresos ADD COLUMN privado BOOLEAN DEFAULT FALSE"))
            # Los que ya estaban los cargó la dueña sola (el empleado no se usaba
            # todavía), pero igual quedan a la vista: esconder de golpe egresos
            # viejos le cambiaría la caja de días ya cerrados a quien la mire.
            con.execute(text("UPDATE egresos SET privado = FALSE WHERE privado IS NULL"))
    # Sin UPDATE que las ponga en FALSE a propósito: el NULL de los egresos
    # viejos significa lo mismo, y el filtro pregunta por `== True`.
    for col, tipo in (("ayudante", "BOOLEAN"), ("empleado_id", "INTEGER"),
                      ("maquina", "BOOLEAN")):
        if col not in ecols:
            with engine.begin() as con:
                con.execute(text(f"ALTER TABLE egresos ADD COLUMN {col} {tipo}"))
    if "depilacion" not in ecols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE egresos ADD COLUMN depilacion BOOLEAN DEFAULT FALSE"))
            # El pago a la ayudante y el alquiler de la máquina son de
            # depilación por definición. No necesita marca en config: si la
            # columna existía, esto no corre.
            con.execute(text("UPDATE egresos SET depilacion = TRUE "
                             "WHERE ayudante = TRUE OR maquina = TRUE"))
    if insp.has_table("excepciones_horario"):
        excols = [c["name"] for c in insp.get_columns("excepciones_horario")]
        if "a_cargo" not in excols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE excepciones_horario ADD COLUMN a_cargo VARCHAR"))
    tecols = [c["name"] for c in insp.get_columns("tipos_egreso")]
    if "privado" not in tecols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE tipos_egreso ADD COLUMN privado BOOLEAN DEFAULT FALSE"))
            con.execute(text("UPDATE tipos_egreso SET privado = FALSE WHERE privado IS NULL"))
    clcols = [c["name"] for c in insp.get_columns("clientes")]
    if "direccion" not in clcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE clientes ADD COLUMN direccion VARCHAR"))
    if "dni" not in clcols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE clientes ADD COLUMN dni VARCHAR"))
    # A qué sesión de depilación pertenece cada cosa. La tabla la crea
    # create_all(); acá van las columnas en las tablas que ya existían.
    if "sesion_id" not in ccols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE comprobantes ADD COLUMN sesion_id INTEGER"))
    if "sesion_id" not in ecols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE egresos ADD COLUMN sesion_id INTEGER"))
    licols = [c["name"] for c in insp.get_columns("liquidaciones")]
    if "sesion_id" not in licols:
        with engine.begin() as con:
            con.execute(text("ALTER TABLE liquidaciones ADD COLUMN sesion_id INTEGER"))
    if insp.has_table("sesiones_depilacion"):
        scols = [c["name"] for c in insp.get_columns("sesiones_depilacion")]
        if "reparto_efectivo" not in scols:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE sesiones_depilacion ADD COLUMN reparto_efectivo BOOLEAN"))
    if insp.has_table("senas"):
        if "con_descuento" not in [c["name"] for c in insp.get_columns("senas")]:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE senas ADD COLUMN con_descuento BOOLEAN"))
        if "negocio" not in [c["name"] for c in insp.get_columns("senas")]:
            with engine.begin() as con:
                con.execute(text("ALTER TABLE senas ADD COLUMN negocio VARCHAR"))
        # Solo las que no tienen: las de antes eran todas de depilación, salvo
        # las que ya se usaron en un ticket de peluquería.
        with engine.begin() as con:
            con.execute(text("UPDATE senas SET negocio = 'pelu' WHERE negocio IS NULL AND comprobante_id IN "
                             "(SELECT id FROM comprobantes WHERE depilacion = FALSE)"))
            con.execute(text("UPDATE senas SET negocio = 'depi' WHERE negocio IS NULL"))

migrar()

# Auto-siembra al iniciar (idempotente): crea catalogo y usuarios si la base esta vacia
try:
    from seed_datos import seed as _seed
    _seed()
except Exception as _e:
    print('Aviso: no se pudo sembrar al iniciar:', _e)

MARCA_DEPI = "sembro_depilacion"

def sembrar_depilacion():
    """Carga la lista de precios de depilación la primera vez que arranca con ella.

    En producción no hay consola —se deploya haciendo push—, así que sin esto la
    lista habría que tipearla en la tablet. Con marca en config para que corra
    UNA sola vez: si no, le pisa a la dueña los precios que haya corregido.
    """
    from sqlalchemy.orm import Session as _S
    from cargar_depilacion import leer_lista, efectivo_de   # un solo lector de la lista
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "depilacion_precios.txt")
    if not os.path.exists(ruta): return
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA_DEPI).first(): return
        ya = db.query(models.Item).filter(models.Item.es_depilacion == True).count()
        nuevas = 0
        if not ya:
            for categoria, nombre, transfer in leer_lista(ruta):
                efectivo = efectivo_de(transfer)
                if not efectivo: continue       # ese precio no cierra: mejor ninguno que uno mal
                db.add(models.Item(categoria=categoria, nombre=nombre, precio=efectivo,
                                   precio_transfer=transfer, es_producto=False,
                                   es_comision=False, es_depilacion=True, activo=True))
                nuevas += 1
        db.add(models.Config(clave=MARCA_DEPI, valor=str(nuevas)))
        db.commit()
        if nuevas: print(f"Lista de depilación sembrada: {nuevas} renglones.")

try:
    sembrar_depilacion()
except Exception as _e:
    print('Aviso: no se pudo sembrar la depilación:', _e)


app = FastAPI(title="Pelu App")

# ---------- caché del navegador ----------
# Sin Cache-Control el navegador no pregunta si el archivo cambió: adivina, y la
# tablet queda días con el JS viejo. Páginas, CSS y JS van con "no-cache";
# tipografías e ícono, un año, y si cambian cambia el nombre del archivo.
CACHE_LARGO = ("/static/fonts/", "/static/favicon")

@app.middleware("http")
async def cabeceras_de_cache(request, call_next):
    resp = await call_next(request)
    ruta = request.url.path
    if ruta.startswith("/api/"):
        # La API no se guarda NUNCA: alcanza un proxy en el medio para que la
        # tablet muestre la caja de ayer. Va no-store y no no-cache, que acá no
        # hay nada que revalidar.
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if ruta.startswith(CACHE_LARGO):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif ruta.startswith("/static/") or resp.headers.get("content-type", "").startswith("text/html"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp

# ---------- estudio de uso ----------
# Microsoft Clarity graba cómo se usan las pantallas, para el rediseño. Se prende
# con CLARITY_ID en Railway y se apaga borrándola: sin la variable no se carga
# nada, y en una copia local no existe.
CLARITY = """(function(c,l,a,r,i,t,y){c[a]=c[a]||function(){(c[a].q=c[a].q||[]).push(arguments)};
t=l.createElement(r);t.async=1;t.src="https://www.clarity.ms/tag/"+i;
y=l.getElementsByTagName(r)[0];y.parentNode.insertBefore(t,y);})(window,document,"clarity","script","__ID__");
document.documentElement.setAttribute("data-clarity-mask","True");
clarity("set","rol",localStorage.getItem("pelu_rol")||"");
"""

def script_clarity(id_proyecto):
    """El script que carga Clarity, o nada si el id no es uno de verdad."""
    if not id_proyecto or not re.fullmatch(r"[a-z0-9]{6,20}", id_proyecto.strip(), re.I):
        return ""
    return CLARITY.replace("__ID__", id_proyecto.strip())

@app.get("/clarity.js")
def clarity_js():
    from fastapi.responses import Response
    return Response(script_clarity(os.environ.get("CLARITY_ID")), media_type="text/javascript",
                    headers={"Cache-Control": "no-cache"})

# ---------- esquemas ----------
# La tabla `ventas` ya no se escribe: los modelos quedan para que el backup
# levante las filas históricas de una base que todavía las tenga.
class ClienteIn(BaseModel):
    nombre: str; telefono: str | None = None; alias: str | None = None; notas: str | None = None; direccion: str | None = None; dni: str | None = None
class ClienteEdit(BaseModel):
    nombre: str | None = None; telefono: str | None = None; alias: str | None = None; notas: str | None = None; activo: bool | None = None; direccion: str | None = None; dni: str | None = None
class ItemIn(BaseModel):
    categoria: str; nombre: str; precio: int = 0; es_producto: bool = False
    es_comision: bool = False; comision_pct: int | None = None
    es_depilacion: bool = False
    duracion_min: int | None = None
    # Depilación se carga al revés que la peluquería: la lista impresa son los
    # precios de TRANSFERENCIA y el de efectivo sale de ahí. Si viene este, manda.
    precio_transfer: int | None = None
class ItemEdit(BaseModel):
    categoria: str | None = None; nombre: str | None = None; precio: int | None = None; activo: bool | None = None
    es_comision: bool | None = None; es_producto: bool | None = None
    es_depilacion: bool | None = None
    comision_pct: int | None = None
    duracion_min: int | None = None       # 0 la saca
class ItemLote(BaseModel):
    id: int; precio: int | None = None; categoria: str | None = None
class ItemsLoteIn(BaseModel):
    items: list[ItemLote]
class ComisionesIn(BaseModel):
    ids: list[int]
    pct: int | None = None                # None o 0 = ese servicio no paga comisión
class RenombrarCat(BaseModel):
    viejo: str; nuevo: str
class LineaCompIn(BaseModel):
    item_id: int | None = None; cantidad: int = 1; precio_custom: int | None = None; nombre: str | None = None
    ajuste_pct: int = 0                      # ajuste de esta línea, con signo: -10 descuenta, +15 recarga
    ajuste_monto: int = 0                    # o en pesos por unidad: -2000 descuenta, +1500 recarga
    ajuste_nombre: str | None = None         # motivo, si salió de la lista de ajustes
class ExtraIn(BaseModel):
    concepto: str; monto: int
class MixtoIn(BaseModel):
    efectivo: int                         # la plata que entrega; lo que queda va por transferencia
    alias: str | None = None
class DejaIn(BaseModel):
    monto: int                            # la plata que deja hoy; el resto queda a cuenta
    forma: str = "efectivo"               # "efectivo" | "transfer"
    alias: str | None = None
class ComprobanteIn(BaseModel):
    tipo: str; cliente_id: int | None = None; cliente_nombre: str | None = None; peluquero: str | None = None
    forma_pago: str = "efectivo"
    descuento_pct: int = 0; descuento_nombre: str | None = None; mostrar_motivo: bool = False
    fecha: str | None = None              # 'YYYY-MM-DD' argentino: para anotar un servicio de otro día
    lineas: list[LineaCompIn]
    extras: list[ExtraIn] = []            # cargos que ningún descuento toca
    # Cobrar en el MISMO pedido que crea el comprobante. Lo usa depilación, que
    # cobra siempre entero: en tres llamadas —crear, aplicar señas, cobrar— la
    # que no llega deja el ticket cobrado a medias y con deuda.
    aplicar_senas: bool = False
    cobrar: bool = False
    alias: str | None = None              # a qué cuenta entró, cuando `cobrar` es por transferencia
    mixto: MixtoIn | None = None          # cobrar entero, parte en efectivo y el resto por transferencia
    deja: DejaIn | None = None            # a cuenta, con una parte que paga hoy
    # La arma la pantalla una vez por cobro y la repite en cada reintento.
    clave: str | None = Field(None, max_length=64)
class PagoIn(BaseModel):
    monto: int; forma_pago: str; alias: str | None = None; saldado: int | None = None
    # True = este abono cierra la venta, así que la plata pertenece al día del
    # servicio. False = está saldando una deuda vieja, y entra el día de hoy.
    del_servicio: bool = False
    # True = es efectivo y lleva el 10%: lo saldado lo calcula el backend.
    descuento_efectivo: bool = False
    clave: str | None = Field(None, max_length=64)
class FormaIn(BaseModel):
    nombre: str
class DescuentoIn(BaseModel):
    nombre: str; porcentaje: int; mostrar_motivo: bool = False
class AjusteItemIn(BaseModel):
    nombre: str; porcentaje: int = 0      # con signo: negativo descuenta, positivo recarga
    monto: int = 0                        # o en pesos por unidad, también con signo
class DescuentoEdit(BaseModel):
    nombre: str | None = None; porcentaje: int | None = None
    mostrar_motivo: bool | None = None; activo: bool | None = None
class EgresoIn(BaseModel):
    # Sin 'privado': lo decide el TIPO al cargar. Con los dos, son dos formas de
    # decir lo mismo que tarde o temprano se contradicen.
    tipo: str; concepto: str | None = None; monto: int; forma_pago: str | None = None; notas: str | None = None
    fecha: str | None = None              # 'YYYY-MM-DD' argentino: para anotar un gasto de otro día
class EgresoEdit(BaseModel):
    tipo: str | None = None; concepto: str | None = None; monto: int | None = None
    forma_pago: str | None = None; notas: str | None = None
class TipoEgresoIn(BaseModel):
    nombre: str; privado: bool = False    # privado solo lo puede pedir la dueña
class TipoEgresoEdit(BaseModel):
    nombre: str | None = None; privado: bool | None = None
class EmpleadoIn(BaseModel):
    nombre: str
class EmpleadoEdit(BaseModel):
    nombre: str | None = None; activo: bool | None = None
    valor_hora: int | None = None; cobra_sueldo: bool | None = None
    fijo_semanal: int | None = None       # 0 lo saca
class PinIn(BaseModel):
    pin: str | None = None               # None o vacío = le saca el código
class EntrarSueldoIn(BaseModel):
    empleado_id: int; pin: str
class SueldosConfigIn(BaseModel):
    pago_ayudante: int | None = None
    depi_a_cargo: str | None = None       # "" saca el defecto y vuelve a deducirse
class GastoDepiIn(BaseModel):
    monto: int
    sesion_id: int | None = None          # la abierta si no viene
    fecha: str | None = None              # a qué caja va; por defecto hoy
    tipo: str | None = None; concepto: str | None = None; forma_pago: str | None = None
    ayudante: bool = False
    ayudante_id: int | None = None        # si la ayudante es del salón
    maquina: bool = False                 # el alquiler de la máquina de la sesión
class TandaIn(BaseModel):
    desde: str; hasta: str
class HorasIn(BaseModel):
    empleado_id: int; fecha: str
    # Lo normal es el horario; los minutos sueltos quedan para una pantalla vieja
    # que todavía esté abierta en la tablet. Sin tandas y sin minutos: no vino.
    tandas: list[TandaIn] | None = None
    minutos: int | None = None
    falta: bool = False                   # "no vine": se guarda dicho, sin horas
class MinutosTrabajoIn(BaseModel):
    # Uno de los dos: linea_id si el trabajo salió de un comprobante, trabajo_id
    # si es suelto. Los sueltos nacen con la duración puesta, pero se tiene que
    # poder corregir: un cero de más ahí le descuenta horas del sueldo.
    empleado_id: int; minutos: int
    linea_id: int | None = None; trabajo_id: int | None = None
class TrabajoSueltoIn(BaseModel):
    empleado_id: int; item_id: int; fecha: str
    cantidad: int = 1; minutos: int = 0
class PeluqueroIn(BaseModel):
    peluquero: str
class NombreEdit(BaseModel):
    nombre: str
class AjusteItemEdit(BaseModel):
    nombre: str | None = None; porcentaje: int | None = None; monto: int | None = None
class StockIn(BaseModel):
    stock_actual: int; stock_minimo: int = 0
class ConsumoIn(BaseModel):
    item_id: int; cantidad: int = 1; motivo: str | None = None
class LoginIn(BaseModel):
    usuario: str; password: str
class UsuarioIn(BaseModel):
    usuario: str; password: str; rol: str = "empleado"
class UsuarioEdit(BaseModel):
    usuario: str | None = None; password: str | None = None; rol: str | None = None
class PasswordIn(BaseModel):
    nueva: str
class FondoIn(BaseModel):
    valor: int; fecha: str | None = None
class NombreIn(BaseModel):
    nombre: str
class SenaIn(BaseModel):
    # `monto` es la plata que entra. `valor` es lo que vale en la lista de
    # transferencia y, en una de peluquería en efectivo, entra el 10% menos.
    cliente_id: int; monto: int | None = None; valor: int | None = None
    forma_pago: str = "Efectivo"; alias: str | None = None; notas: str | None = None
    negocio: str = "depi"                 # "pelu" o "depi"
class TurnoIn(BaseModel):
    fecha: str | None = None; hora: str; cliente: str; cliente_id: int | None = None; servicio: str; peluquero: str | None = None; notas: str | None = None
    duracion_min: int = 30
class TramoIn(BaseModel):
    dia_semana: int; desde: str; hasta: str
class AbrirDiaIn(BaseModel):
    fecha: str; empleados: list[int]
    desde: str; hasta: str; motivo: str | None = None
    a_cargo: str | None = None            # quién lleva el día, para la depilación
class HorarioIn(BaseModel):
    # La semana entera de una. Mandar tramos sueltos dejaría estados a medio
    # guardar —el lunes nuevo con el martes viejo— y nadie sabría cuál es el bueno.
    tramos: list[TramoIn]
class ExcepcionIn(BaseModel):
    empleado_id: int; fecha: str
    desde: str | None = None; hasta: str | None = None   # los dos en None = no viene
    # El segundo tramo, para el día que corta al mediodía. Dos campos y no una
    # lista: con una lista habría que validar solapamientos de N tramos para un
    # caso que no existe.
    desde2: str | None = None; hasta2: str | None = None
    motivo: str | None = None
    # Una ausencia dura varios días: vacaciones, una licencia. Sin esto habría
    # que cargar el mismo día catorce veces.
    hasta_fecha: str | None = None        # 'YYYY-MM-DD', inclusive
class NotaIn(BaseModel):
    texto: str; fecha: str | None = None

# ---------- Huso horario ----------

"""Zona horaria. Todo se guarda en UTC, pero "hoy" es el día ARGENTINO.

   Argentina es UTC−3 todo el año, así que alcanza un corrimiento fijo. El
   servidor corre en UTC: a partir de las 21:00 argentinas ya está en el día
   siguiente, y lo cargado de noche cae en la caja del día que viene.
"""
HORAS_ARG = 3
# El huso, para cuando hay que ESCRIBIR una fecha argentina con su offset a la
# vista. hora_argentina() resta las horas pero no toca el tzinfo, que es lo que
# quiere casi todo el código; acá el -03:00 tiene que quedar escrito.
ARGENTINA = timezone(timedelta(hours=-HORAS_ARG))

def fecha_hora_now_utc():
    return datetime.now(timezone.utc)

def hora_argentina(dt):
    return dt - timedelta(hours=HORAS_ARG)

def hoy_argentina():
    """La fecha de hoy EN EL LOCAL, no la del servidor."""
    return hora_argentina(fecha_hora_now_utc()).date()

def _rango_dia(d):
    """Ventana en UTC que cubre el día argentino `d`.

    El día del local —00:00 a 24:00 en Argentina— es de 03:00 a 03:00 UTC."""
    ini = datetime(d.year, d.month, d.day) + timedelta(hours=HORAS_ARG)
    return ini, ini + timedelta(days=1)

_SEPARA_PALABRA = re.compile(r"([^\W\d_]+)", re.UNICODE)

# Partículas que en castellano van en minúscula dentro de un nombre: se escribe
# "María de los Ángeles", no "María De Los Ángeles". Nunca se aplica a la
# primera palabra: "De Luca" como apellido sí lleva mayúscula.
_PARTICULAS = {"de", "del", "la", "las", "los", "y", "e", "da", "das", "do",
               "dos", "van", "von", "di", "der", "el"}

def nombre_propio(s: str) -> str:
    """Cada palabra con la inicial en mayúscula, salvo las partículas.

    Se normaliza al GUARDAR y no solo al mostrar, o el mismo cliente queda
    escrito de tres formas. No usa str.title(), que parte también en los
    apóstrofos: acá se parte solo por letras.
    """
    if not s:
        return s
    limpio = " ".join(s.split())      # de paso, espacios dobles al tipear apurado
    primera = [True]                  # la primera palabra siempre va en mayúscula

    def cap(m):
        pal = m.group(1)
        arranque = primera[0]
        primera[0] = False
        if not arranque and pal.lower() in _PARTICULAS:
            return pal.lower()
        return pal[:1].upper() + pal[1:].lower()

    return _SEPARA_PALABRA.sub(cap, limpio)

# Un paréntesis AL FINAL del nombre: "Mónica (mamá de Sofía)" → "Mónica" + "mamá de Sofía".
_COLA_PARENTESIS = re.compile(r"\s*\(([^()]*)\)\s*$")

# Vive acá arriba porque la migración de peluqueros, que corre al importar el
# módulo, lo necesita antes que los endpoints que lo usan.
def _renombrar_en(db, columna, viejo: str, nuevo: str) -> int:
    """Cambia el nombre copiado en los movimientos ya cargados."""
    if viejo == nuevo: return 0
    return db.query(columna.class_).filter(columna == viejo).update(
        {columna: nuevo}, synchronize_session=False)

def migrar_peluqueros_a_empleados():
    """Los nombres que ya se escribieron a mano pasan a ser empleados.

    Sin esto los comprobantes viejos apuntan a nombres que no están en ninguna
    lista. Corre UNA vez, con marca en config: si no, cada reinicio le devuelve
    los empleados que la dueña desactivó a propósito.
    """
    MARCA_EMPLEADOS = "migro_peluqueros_a_empleados"
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        # Corte de arranque de los sueldos: sin esto, marcar un ítem a comisión
        # deja pendientes todos los de la historia del local. Con su propia
        # condición y no con la marca, que una base ya migrada se quedaría sin
        # corte para siempre.
        if not db.query(models.Config).filter_by(clave="sueldos_desde").first():
            db.add(models.Config(clave="sueldos_desde",
                                 valor=fecha_hora_now_utc().replace(tzinfo=None).isoformat()))
            db.commit()
        if db.query(models.Config).filter_by(clave=MARCA_EMPLEADOS).first():
            return
        # A la forma canónica con nombre_propio(), la misma que usa el alta: si
        # no, "Carla", "carla " y "CARLA" son tres empleadas y el sueldo sale
        # partido en tres.
        canonico = {}
        for tabla in (models.Comprobante.peluquero, models.Turno.peluquero, models.Venta.peluquero):
            for (n,) in db.query(tabla).filter(tabla.isnot(None)).distinct():
                if n and n.strip():
                    canonico[n] = nombre_propio(n.strip())

        # Y lo ya cargado se normaliza también. Si la lista dice "Carla" pero los
        # comprobantes siguen diciendo "carla ", no hay forma de asociarlos y la
        # tabla no arregló nada.
        for crudo, limpio in canonico.items():
            if crudo != limpio:
                _renombrar_en(db, models.Comprobante.peluquero, crudo, limpio)
                _renombrar_en(db, models.Turno.peluquero, crudo, limpio)
                _renombrar_en(db, models.Venta.peluquero, crudo, limpio)

        # Ordenados para que el alta sea igual en cualquier base, y así los id de
        # una restauración coincidan con los del original.
        nuevos = 0
        for n in sorted(set(canonico.values())):
            if not db.query(models.Empleado).filter(models.Empleado.nombre == n).first():
                db.add(models.Empleado(nombre=n)); nuevos += 1
        db.add(models.Config(clave=MARCA_EMPLEADOS, valor=str(nuevos)))
        db.commit()
        if nuevos:
            print(f"Migración: {nuevos} empleado(s) dados de alta desde los nombres ya cargados.")

def migrar_notas_entre_parentesis():
    """Saca del nombre el aclarador entre paréntesis y lo pasa a las notas.

    Un aclarador adentro del nombre ensucia el buscador, el historial y el papel.
    Corre UNA vez, con marca en config, para no borrarle un paréntesis que
    alguien escriba a propósito; solo mueve el del final y no duplica nada.
    """
    MARCA = "migro_notas_parentesis"
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA).first():
            return
        movidos = 0
        for cli in db.query(models.Cliente).filter(models.Cliente.nombre.like("%(%")):
            m = _COLA_PARENTESIS.search(cli.nombre or "")
            if not m:
                continue
            aclaracion = m.group(1).strip()
            limpio = _COLA_PARENTESIS.sub("", cli.nombre).strip()
            if not aclaracion or not limpio:
                continue          # "(sin nombre)" o similar: mejor no tocarlo
            previas = (cli.notas or "").strip()
            if aclaracion.lower() not in previas.lower():
                cli.notas = f"{previas} · {aclaracion}".strip(" ·") if previas else aclaracion
            cli.nombre = nombre_propio(limpio)
            movidos += 1
        db.add(models.Config(clave=MARCA, valor=str(movidos)))
        db.commit()
        if movidos:
            print(f"Migración: {movidos} cliente(s) con el paréntesis pasado a notas.")

def migrar_nombres_a_capitalizados():
    """Capitaliza los nombres de clientes ya cargados, una sola vez.

    Toca también el nombre copiado en el comprobante, que es el que sale impreso
    y no se regenera. Va por nombres distintos y no por fila: mil tickets de la
    misma clienta son un solo nombre que arreglar.
    """
    MARCA = "capitalice_nombres"
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA).first():
            return
        tocados = 0
        for cli in db.query(models.Cliente).all():
            bien = nombre_propio(cli.nombre or "")
            if bien and bien != cli.nombre:
                cli.nombre = bien; tocados += 1
        nombres = [n for (n,) in db.query(models.Comprobante.cliente_nombre)
                                   .filter(models.Comprobante.cliente_nombre.isnot(None))
                                   .distinct() if n]
        for viejo in nombres:
            bien = nombre_propio(viejo)
            if bien and bien != viejo:
                db.query(models.Comprobante).filter(
                    models.Comprobante.cliente_nombre == viejo).update(
                    {"cliente_nombre": bien}, synchronize_session=False)
        db.add(models.Config(clave=MARCA, valor=str(tocados)))
        db.commit()
        if tocados:
            print(f"Migración: {tocados} nombre(s) de cliente capitalizados.")


try:
    migrar_notas_entre_parentesis()
except Exception as _e:
    print("Aviso: no se pudo migrar los nombres entre paréntesis:", _e)

try:
    migrar_nombres_a_capitalizados()
except Exception as _e:
    print("Aviso: no se pudieron capitalizar los nombres:", _e)

try:
    migrar_peluqueros_a_empleados()
except Exception as _e:
    print("Aviso: no se pudo pasar los peluqueros a empleados:", _e)

# ---------- auth ----------
def usuario_actual(authorization: str = Header(default="")):
    token = authorization.replace("Bearer ", "").strip()
    payload = auth.verificar_token(token)
    if not payload:
        raise HTTPException(401, "No autorizado")
    return payload

def solo_dueno(user = Depends(usuario_actual)):
    if user.get("rol") != "dueno":
        raise HTTPException(403, "Requiere rol dueño")
    return user

def es_dueno(user) -> bool:
    """Si el que pide es la dueña.

    Casi todo lo de Admin lo maneja también el empleado: es la parte que cambia
    con el día a día. Queda reservado lo que no tiene vuelta atrás o no es asunto
    suyo: usuarios, backup, fondo de caja, reportes y stock.
    """
    return (user or {}).get("rol") == "dueno"

LARGO_MINIMO_MOTIVO = 3

def exigir_motivo(motivo: str | None) -> str:
    """El motivo de una anulación, o 400.

    Siempre obligatorio, en cualquier pantalla y para cualquier rol. Una
    anulación sin explicación deja el número del día distinto y a nadie que
    pueda contar qué pasó, que es exactamente el agujero que esto tapa.
    """
    m = (motivo or "").strip()
    if len(m) < LARGO_MINIMO_MOTIVO:
        raise HTTPException(400, "Hace falta decir por qué se anula")
    return m

def exigir_poder_anular(db, user, fecha, comp=None):
    """Que el que anula pueda tocar la caja de ESE día, o 403.

    El empleado anula lo de hoy: la caja de ayer ya cuadró y cambiarla de atrás
    le mueve un arqueo que alguien ya firmó. La dueña anula cualquier fecha
    —a veces el error aparece a la semana— y queda registrado igual que el resto.

    En depilación la unidad de la plata es la sesión y no el día: una jornada se
    trabaja uno o varios días y la cuenta se cierra al cerrarla. Mientras esté
    abierta, el empleado puede corregir lo suyo aunque sea de anteayer.
    """
    if es_dueno(user):
        return
    if fecha and hora_argentina(fecha).date() == hoy_argentina():
        return
    if comp is not None and comp.depilacion and comp.sesion_id:
        ses = db.get(models.SesionDepilacion, comp.sesion_id)
        if ses and not ses.cerrada:
            return
    raise HTTPException(403, "Solo la dueña puede anular algo de otro día")

def _no_privado(col):
    """Condición SQL para "esto NO es privado", contando el NULL como que no.

    No alcanza con `col != True`: en SQL NULL != True da NULL y la fila no entra.
    Filas con NULL las escribe `restaurar_backup.py` levantando un backup viejo,
    y esos egresos desaparecían de la caja del empleado sin que nada avisara.
    """
    return or_(col == False, col.is_(None))

def _pago_cuenta():
    """Condición SQL para "este cobro todavía vale": los anulados no.

    Va en TODAS las consultas que preguntan cuánto se pagó, no solo en las de
    la caja. El NULL cuenta como que no, igual que en `_no_privado`: lo escribe
    un restore de un backup viejo y si no, esos cobros desaparecerían.
    """
    return _no_privado(models.Pago.anulado)

def _no_depi(col):
    """Condición SQL para "esto NO es depilación", con el mismo cuidado del NULL.

    Los ítems cargados antes de que existiera la columna la tienen en NULL, y con
    `col != True` a secas ninguno entra: el catálogo viejo dejaría de pagar
    comisión.
    """
    return or_(col == False, col.is_(None))

"""Buscar sin depender de los acentos: "nunez" encuentra a "Núñez".

   Se sacan los acentos de las dos puntas. Del lado de la base van REPLACE
   anidados, que es feo pero es lo único que anda igual en SQLite y en
   PostgreSQL: unaccent es de Postgres y el lower() de SQLite no toca la Ú.
"""
_ACENTOS = {"á":"a","é":"e","í":"i","ó":"o","ú":"u","ü":"u","ñ":"n",
            "Á":"a","É":"e","Í":"i","Ó":"o","Ú":"u","Ü":"u","Ñ":"n"}

def _plano(texto: str) -> str:
    """El texto buscado, en minúscula y sin acentos."""
    salida = (texto or "").lower()
    for acentuada, plana in _ACENTOS.items():
        salida = salida.replace(acentuada, plana)
    return salida

def _plano_sql(col):
    """La misma cuenta que _plano(), pero para que la haga la base."""
    expr = col
    for acentuada, plana in _ACENTOS.items():
        expr = func.replace(expr, acentuada, plana)
    return func.lower(expr)

def _busca(col, texto: str):
    """Condición 'esta columna contiene ese texto', sin importar acentos ni mayúsculas."""
    return _plano_sql(col).like(f"%{_plano(texto)}%")

FORMAS_COMPROBANTE = ("efectivo", "transfer", "mixto", "cuenta")

# Más que esto por unidad no se cobra nada en el local: un precio así es una tecla
# que se quedó apretada. Sin tope llegaba a la base y PostgreSQL lo rebotaba con un 500.
TOPE_PRECIO = 10_000_000

# El papel tiene 48 columnas: un nombre más largo que esto ocupa media hoja.
LARGO_NOMBRE = 60
LARGO_CLIENTE = 80

def exigir_largo(texto: str | None, maximo: int, que: str) -> None:
    if texto and len(texto.strip()) > maximo:
        raise HTTPException(400, f"{que} es muy largo: van hasta {maximo} letras")

def exigir_precio_real(precio: int, que: str) -> None:
    if precio > TOPE_PRECIO:
        raise HTTPException(400, f"El precio de {que} no parece real: es más de $10.000.000")

def validar_numeros(c) -> None:
    """Los topes de un comprobante nuevo. Las pantallas ya los ponen, pero la
    cuenta de la plata no puede depender de que la pantalla los ponga."""
    if c.forma_pago not in FORMAS_COMPROBANTE:
        raise HTTPException(400, f'"{c.forma_pago}" no es una forma de cobro')
    if not 0 <= (c.descuento_pct or 0) <= 100:
        raise HTTPException(400, "El descuento va de 0 a 100%")
    exigir_largo(c.cliente_nombre, LARGO_CLIENTE, "El nombre del cliente")
    for ln in c.lineas:
        que = ln.nombre or "una línea"
        if not ln.item_id: exigir_largo(ln.nombre, LARGO_NOMBRE, "El nombre del ítem")
        if ln.cantidad < 1: raise HTTPException(400, f"La cantidad de {que} tiene que ser al menos 1")
        if (ln.ajuste_pct or 0) < -100: raise HTTPException(400, f"El ajuste de {que} no puede bajar de −100%")
        if not ln.item_id and (ln.precio_custom is None or ln.precio_custom <= 0):
            raise HTTPException(400, f"Falta el precio de {que}")
        if ln.precio_custom: exigir_precio_real(ln.precio_custom, que)
        if ln.ajuste_monto: exigir_precio_real(abs(ln.ajuste_monto), f"el ajuste de {que}")
        if ln.cantidad > 1000: raise HTTPException(400, f"La cantidad de {que} no parece real")
    for ex in c.extras:
        if (ex.monto or 0) < 0:
            raise HTTPException(400, f'El extra "{ex.concepto}" no puede ser negativo: los descuentos van en la lista de descuentos')
        exigir_precio_real(ex.monto or 0, f'el extra "{ex.concepto}"')
        exigir_largo(ex.concepto, LARGO_NOMBRE, "El concepto del extra")

def calcular_transfer(precio_efectivo: int) -> int:
    """Precio de transferencia = efectivo x 1.1111, redondeado PARA ARRIBA a múltiplo de 100."""
    bruto = precio_efectivo * 1.1111
    return math.ceil(bruto / 100) * 100

def precio_con_ajuste(base: int, pct: int | None, monto: int | None = 0) -> int:
    """Precio unitario con el ajuste de la línea aplicado.

    POR UNIDAD, con signo y excluyentes: porcentaje O monto fijo, y si vinieran
    los dos manda el monto. El monto se resta igual de las dos listas, así que
    la diferencia entre ellas no se mueve. Nunca baja de 0.
    """
    base = base or 0
    if monto:
        return max(base + monto, 0)
    if not pct:
        return base
    return round(base * (100 + pct) / 100)

def get_fondo(db) -> int:
    c = db.query(models.Config).filter_by(clave="fondo_caja").first()
    return int(c.valor) if c else 0

def get_fondo_dia(db, d) -> int:
    """Fondo del día d. Si ese día no tiene fondo propio, arrastra el último
    cargado en una fecha anterior o igual. Si no hay ninguno, cae al global viejo."""
    iso = d.isoformat()
    f = db.query(models.FondoCaja).filter(models.FondoCaja.fecha == iso).first()
    if f:
        return f.monto
    prev = (db.query(models.FondoCaja)
              .filter(models.FondoCaja.fecha <= iso)
              .order_by(models.FondoCaja.fecha.desc()).first())
    if prev:
        return prev.monto
    return get_fondo(db)

def pagos_por_comprobante(db, comps) -> dict:
    """Todos los pagos de una tanda de comprobantes, en UNA consulta.

    Sin esto, estado_comprobante() pide los pagos de a un comprobante por vez: con
    1.500 tickets son 1.500 consultas solo para eso (el clásico N+1), y el historial
    se va a más de un segundo. Acá se traen todos juntos y se indexan en memoria.
    """
    ids = [c.id for c in comps]
    if not ids: return {}
    agrupados = {}
    # SQLite tiene un tope de parámetros por consulta, así que se va de a tandas
    for i in range(0, len(ids), 500):
        for p in db.query(models.Pago).filter(models.Pago.comprobante_id.in_(ids[i:i+500]),
                                              _pago_cuenta()):
            agrupados.setdefault(p.comprobante_id, []).append(p)
    return agrupados

def con_relaciones(query):
    """Trae líneas y extras de toda la tanda en una consulta por relación,
    en vez de una por comprobante."""
    return query.options(selectinload(models.Comprobante.lineas),
                         selectinload(models.Comprobante.extras))

def _cuenta(comp, en_efectivo: bool) -> dict:
    """Los renglones de la cuenta de un comprobante, en una de las dos listas."""
    # El extra por dificultad se sacó; los comprobantes nuevos lo tienen en 0.
    # Se sigue sumando para que los viejos den el mismo total de siempre.
    extra = comp.extra_dificultad or 0
    total_transfer = comp.total_lista                                    # suma en lista transfer
    # Las dos listas llevan el mismo ajuste por línea, así los totales quedan parejos.
    total_efectivo = sum(precio_con_ajuste(l.precio_efectivo, l.ajuste_pct, l.ajuste_monto) * l.cantidad
                         for l in comp.lineas)
    if en_efectivo:
        desc_efectivo = total_transfer - total_efectivo                  # diferencia entre listas
        subtotal = total_efectivo + extra
    else:
        desc_efectivo = 0
        subtotal = total_transfer + extra
    # El descuento de listado (jubilado) va sobre el subtotal YA con el descuento efectivo restado.
    desc_jubilado = round(subtotal * (comp.descuento_pct or 0) / 100)
    # Los extras entran al final, después de TODOS los descuentos: son cargos que
    # no se negocian (traslado, un producto que se lleva, etc.).
    extras_total = sum(e.monto or 0 for e in comp.extras)
    return {"extra": extra, "total_transfer": total_transfer, "desc_efectivo": desc_efectivo,
            "subtotal": subtotal, "desc_jubilado": desc_jubilado, "extras_total": extras_total,
            "total_final": subtotal - desc_jubilado + extras_total}

def saldado_por_efectivo(est: dict, monto: int) -> int:
    """Cuánto de la cuenta tapa `monto` pagado en efectivo.

    Va por la proporción entre los dos totales del comprobante y no por un 10%
    suelto: así la cuenta entera en efectivo sale exactamente lo de la lista de
    efectivo, igual que si se hubiera facturado en efectivo.
    """
    if monto >= est["saldo_efectivo"]:
        return est["saldo"]
    if est["total_efectivo"] <= 0:
        return monto
    # Para arriba: pagando en partes, la suma da justo lo de la lista de efectivo.
    return -(-monto * est["total_final"] // est["total_efectivo"])

def estado_comprobante(db, comp, pagos_precargados=None) -> dict:
    """pagos_precargados: mapa {comprobante_id: [pagos]} armado con
    pagos_por_comprobante(). Si viene, no se consulta la base por este comprobante."""
    # El comprobante se precia según su forma: efectivo usa lista efectivo; cualquier otra, transfer.
    en_efectivo = comp.forma_pago == "efectivo"
    c = _cuenta(comp, en_efectivo)
    extra, total_transfer = c["extra"], c["total_transfer"]
    desc_efectivo, subtotal = c["desc_efectivo"], c["subtotal"]
    desc_jubilado, extras_total, total_final = c["desc_jubilado"], c["extras_total"], c["total_final"]
    total_en_efectivo = total_final if en_efectivo else _cuenta(comp, True)["total_final"]

    pagos = (pagos_precargados.get(comp.id, []) if pagos_precargados is not None
             else db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id,
                                               _pago_cuenta()).all())
    pagado = sum((p.saldado if p.saldado is not None else p.monto) for p in pagos)
    ingresado = sum(p.monto for p in pagos)
    # Lo que se cobró de mostrador: la seña no, que ya había entrado antes. Es
    # el total que muestran el papel y las pantallas, y el que cierra la cuenta
    # que se le lee a la clienta: subtotal, menos la seña, menos el descuento.
    cobrado = sum(p.monto for p in pagos if not p.sena_id)
    saldo = total_final - pagado
    # Lo que falta, contado en la lista de efectivo: con eso en efectivo se salda.
    if saldo <= 0 or total_final <= 0 or total_en_efectivo >= total_final:
        saldo_efectivo = saldo
    else:
        saldo_efectivo = -(-saldo * total_en_efectivo // total_final)

    if comp.tipo == "presupuesto": estado = "presupuesto"
    elif pagado <= 0: estado = "pendiente"
    elif saldo <= 0: estado = "pagado"
    else: estado = "parcial"

    return {
        "total_transfer": total_transfer + extra,   # "Precios (transfer)"
        "desc_efectivo": desc_efectivo,             # diferencia entre listas (0 si no es efectivo)
        "subtotal": subtotal,                       # subtotal ya con el descuento efectivo
        "desc_jubilado": desc_jubilado,             # descuento de listado
        "extras_total": extras_total,               # cargos que no toca ningún descuento
        "total_final": total_final,                 # lo que paga el cliente
        "pagado": pagado, "ingresado": ingresado, "cobrado": cobrado,
        "saldo": saldo, "estado": estado,
        "total_efectivo": total_en_efectivo,        # la cuenta entera en la lista de efectivo
        "saldo_efectivo": saldo_efectivo,           # con esto en efectivo se salda
    }

def forma_comprobante(db, comp, pagos_precargados=None) -> str:
    """Forma de pago mostrada: se DEDUCE de los pagos, no se guarda.
    Sin pagos = a cuenta; una sola forma = esa; varias formas = mixto."""
    if comp.tipo == "presupuesto":
        return "—"
    pagos = (pagos_precargados.get(comp.id, []) if pagos_precargados is not None
             else db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id,
                                               _pago_cuenta()).all())
    if not pagos:
        return "A cuenta"
    # La seña ya entró antes: seña más efectivo es un cobro en efectivo, no un mixto.
    formas = {p.forma_pago for p in pagos if not p.sena_id} or {"Seña"}
    if len(formas) == 1:
        return next(iter(formas))              # "Efectivo" o "Transferencia"
    return "Pago mixto"

# Hasta acá se puede retroceder al anotar un servicio olvidado. No es una regla
# contable: es un freno para el error de tipeo (un año mal puesto mandaría la
# venta a una caja de 2024 y nadie la vería nunca más).
DIAS_ATRAS_MAX = 60

def fecha_del_servicio(iso: str | None, ahora, que: str = "un servicio"):
    """Instante UTC que hay que guardar para un servicio hecho el día `iso`.

    Sin `iso` es ahora. Con `iso` se guarda el mediodía argentino de ese día,
    que cae con holgura adentro de la ventana de la caja (03:00 a 03:00 UTC).
    """
    if not iso:
        return ahora
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        raise HTTPException(400, "Fecha inválida (se espera AAAA-MM-DD)")
    hoy = hoy_argentina()
    if d > hoy:
        raise HTTPException(400, f"No se puede anotar {que} con fecha futura")
    if (hoy - d).days > DIAS_ATRAS_MAX:
        raise HTTPException(400, f"No se puede retroceder más de {DIAS_ATRAS_MAX} días")
    if d == hoy:
        return ahora
    return datetime(d.year, d.month, d.day, 12, 0) + timedelta(hours=HORAS_ARG)

def anotado_despues(comp) -> str | None:
    """Fecha ISO en que se anotó el comprobante, SOLO si no es la del servicio.

    Devuelve None en el caso normal (se cargó el mismo día que se atendió), así
    que quien lo lee puede preguntar simplemente "¿hay algo acá?" para saber si
    corresponde aclarar "servicio anotado el ...".
    """
    if not comp.cargado or not comp.fecha:
        return None
    if hora_argentina(comp.cargado).date() == hora_argentina(comp.fecha).date():
        return None
    return comp.cargado.isoformat()

def siguiente_numero_egreso(db) -> int:
    """El próximo correlativo de egreso. Igual que el de los comprobantes: se
    mira el mayor y se le suma uno, sin secuencia de la base, para que ande
    igual en SQLite y en PostgreSQL."""
    ultimo = db.query(models.Egreso).order_by(models.Egreso.numero.desc()).first()
    return ((ultimo.numero or 0) + 1) if ultimo else 1

def siguiente_numero_sena(db) -> int:
    ultima = db.query(models.Sena).order_by(models.Sena.numero.desc()).first()
    return ((ultima.numero or 0) + 1) if ultima else 1

def siguiente_numero(db, tipo: str) -> int:
    """Devuelve el próximo número de la secuencia para ese tipo de comprobante."""
    ultimo = db.query(models.Comprobante).filter(
        models.Comprobante.tipo == tipo
    ).order_by(models.Comprobante.numero.desc()).first()
    return (ultimo.numero + 1) if ultimo else 1

def _es_de_una_sesion(db, e) -> str | None:
    """Por qué Caja no puede tocar este egreso, si es de una sesión de depilación.

    Un gasto de la sesión cambia su reparto, y el egreso de un cierre es plata
    que salió para pagarlo: se tocan desde depilación, con sus reglas, o no se tocan.
    """
    if e.sesion_id:
        ses = db.get(models.SesionDepilacion, e.sesion_id)
        return f"Es un gasto de la sesión de depilación #{ses.numero if ses else e.sesion_id}: se corrige desde Depilación"
    liq = (db.query(models.Liquidacion)
             .filter(models.Liquidacion.egreso_id == e.id, models.Liquidacion.sesion_id.isnot(None)).first())
    if liq:
        ses = db.get(models.SesionDepilacion, liq.sesion_id)
        return f"Es el pago de la sesión de depilación #{ses.numero if ses else liq.sesion_id}: lo pagado no se toca"
    # Un adelanto se descuenta del sueldo: borrado acá, se descontaría igual.
    mov = (db.query(models.MovimientoSueldo)
             .filter(or_(models.MovimientoSueldo.egreso_id == e.id,
                         models.MovimientoSueldo.egreso2_id == e.id)).first())
    if mov:
        return "Es un adelanto de sueldo: se anula desde Sueldos, para que deje de descontarse"
    if db.query(models.Liquidacion).filter(or_(models.Liquidacion.egreso_id == e.id,
                                               models.Liquidacion.egreso2_id == e.id)).first():
        return "Es un sueldo pagado: lo pagado no se toca"
    return None

def _puede_modificar(user, fecha) -> bool:
    # el dueño puede modificar cualquier fecha; el empleado solo lo de hoy
    return user.get("rol") == "dueno" or hora_argentina(fecha).date() == hoy_argentina()

"""Freno a la prueba de contraseñas por fuerza bruta. Vive en memoria.

   Se cuenta por IP y por usuario a la vez, que tapan agujeros distintos. Los
   topes NO son iguales: en el local todos los aparatos salen por la misma IP,
   así que uno bajo dejaría afuera a la dueña porque la empleada se equivocó.
"""
TOPE = {"ip": 25, "us": 8, "pin": 8}
ESPERA_SEG = 300          # 5 minutos de castigo
_fallos: dict[str, list[float]] = {}

def _recientes(clave: str) -> list[float]:
    ahora = time.monotonic()
    quedan = [t for t in _fallos.get(clave, []) if ahora - t < ESPERA_SEG]
    if quedan: _fallos[clave] = quedan
    else: _fallos.pop(clave, None)
    return quedan

def _frenado(claves) -> int:
    """Segundos que faltan para poder volver a probar. 0 = puede intentar."""
    espera = 0
    for c in claves:
        intentos = _recientes(c)
        if len(intentos) >= TOPE[c.split(":")[0]]:
            espera = max(espera, int(ESPERA_SEG - (time.monotonic() - intentos[0])) + 1)
    return espera

@app.post("/api/login")
def login(datos: LoginIn, request: Request, db: Session = Depends(get_db)):
    usuario = datos.usuario.strip()
    # request.client puede venir vacío detrás de un proxy raro: ahí queda solo el
    # freno por usuario, que igual sirve.
    ip = request.client.host if request.client else "?"
    claves = [f"ip:{ip}", f"us:{usuario.lower()}"]

    faltan = _frenado(claves)
    if faltan:
        raise HTTPException(429, f"Demasiados intentos. Probá de nuevo en {faltan//60+1} min.")

    u = db.query(models.Usuario).filter(models.Usuario.usuario == usuario).first()
    if not u or not hmac.compare_digest(u.hash, auth.hash_password(datos.password, u.salt)):
        ahora = time.monotonic()
        for c in claves: _fallos.setdefault(c, []).append(ahora)
        print(f"Login fallido: usuario={usuario!r} ip={ip}")
        raise HTTPException(401, "Usuario o contraseña incorrectos")

    for c in claves: _fallos.pop(c, None)      # entró bien: se limpia el contador
    return {"token": auth.crear_token(u.usuario, u.rol), "rol": u.rol, "usuario": u.usuario}

# Las contraseñas con las que se crean los usuarios la primera vez. Están en
# seed_datos.py, que es público como todo el repositorio: mientras alguien siga
# usando una de estas, no hay contraseña que valga.
PASSWORDS_DE_FABRICA = {"dueno": "dueno1234", "empleado": "empleado1234"}

def con_password_de_fabrica(db) -> list[str]:
    """Usuarios que todavía tienen la contraseña con la que se crearon."""
    flojos = []
    for u in db.query(models.Usuario):
        original = PASSWORDS_DE_FABRICA.get(u.usuario)
        if original and hmac.compare_digest(u.hash, auth.hash_password(original, u.salt)):
            flojos.append(u.usuario)
    return flojos

@app.get("/api/yo")
def yo(user = Depends(usuario_actual), db: Session = Depends(get_db)):
    # Se avisa acá, y no en una pantalla suelta, porque /api/yo lo llama cada
    # pantalla al abrirse: el aviso aparece en toda la app hasta que se arregle.
    # El empleado ve solo lo suyo; el dueño ve todas las que faltan cambiar.
    flojos = con_password_de_fabrica(db)
    mias = user.get("usuario") in flojos
    return {**user,
            "password_de_fabrica": mias,
            "usuarios_sin_cambiar": flojos if user.get("rol") == "dueno" else []}

"""Un usuario por rol: con varias cuentas del mismo, "lo que anotó el empleado"
   deja de querer decir algo.

   El tope se controla al crear y al cambiar el rol, no al arrancar: una base que
   quedó con dos no pierde el acceso de golpe.
"""
ROLES = ("dueno", "empleado")

def _rol_ocupado(db, rol: str, salvo_id: int | None = None):
    q = db.query(models.Usuario).filter(models.Usuario.rol == rol)
    if salvo_id is not None:
        q = q.filter(models.Usuario.id != salvo_id)
    return q.first()

def _chequear_rol_libre(db, rol: str, salvo_id: int | None = None):
    if rol not in ROLES:
        raise HTTPException(400, "Rol inválido")
    ya = _rol_ocupado(db, rol, salvo_id)
    if ya:
        comose = "dueña" if rol == "dueno" else "empleado"
        raise HTTPException(400, f"Ya hay un usuario {comose} ({ya.usuario}). "
                                 f"Cambiale la contraseña a ese, o borralo antes de crear otro.")

# Largo mínimo de una contraseña NUEVA: se pide al ponerla y no al usarla. Las
# que ya están siguen andando aunque sean más cortas, y no por comodidad: lo
# guardado es el hash y de un hash no se saca el largo.
LARGO_MINIMO_PASS = 8

def _validar_password(p: str):
    if len(p or "") < LARGO_MINIMO_PASS:
        raise HTTPException(400, f"La contraseña tiene que tener al menos {LARGO_MINIMO_PASS} caracteres")

@app.post("/api/usuarios")
def crear_usuario(u: UsuarioIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    if db.query(models.Usuario).filter(models.Usuario.usuario == u.usuario.strip()).first():
        raise HTTPException(400, "Ese usuario ya existe")
    _chequear_rol_libre(db, u.rol)
    _validar_password(u.password)
    s = auth.nuevo_salt()
    db.add(models.Usuario(usuario=u.usuario.strip(), salt=s, hash=auth.hash_password(u.password, s), rol=u.rol))
    db.commit(); return {"ok": True}

@app.put("/api/usuarios/password")
def cambiar_password(p: PasswordIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    u = db.query(models.Usuario).filter(models.Usuario.usuario == user["usuario"]).first()
    _validar_password(p.nueva)
    u.salt = auth.nuevo_salt(); u.hash = auth.hash_password(p.nueva, u.salt)
    db.commit(); return {"ok": True}

# ---------- catalogo (lectura: cualquier usuario logueado) ----------
@app.get("/api/categorias")
def categorias(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    filas = db.query(models.Item.categoria).filter(models.Item.activo == True).distinct().all()
    return sorted([f[0] for f in filas])

@app.get("/api/items")
def items(categoria: str, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    q = db.query(models.Item).filter(models.Item.categoria == categoria, models.Item.activo == True)
    # La categoría viene aunque se haya pedido por categoría: quien recibe esto no
    # siempre sabe cuál pidió —el modo edición de Admin junta ítems de varias— y
    # sin el dato no puede decir de dónde salió cada uno.
    return [{"id": i.id, "nombre": i.nombre, "precio": i.precio, "categoria": i.categoria,
             "precio_transfer": i.precio_transfer,
             "es_producto": i.es_producto, "es_comision": bool(i.es_comision),
             "es_depilacion": bool(i.es_depilacion),
             "comision_pct": i.comision_pct, "duracion_min": i.duracion_min} for i in q]

@app.get("/api/items/all")
def items_all(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    q = db.query(models.Item).filter(models.Item.activo == True).order_by(models.Item.nombre)
    return [{"id": i.id, "nombre": i.nombre, "precio": i.precio, "categoria": i.categoria, "precio_transfer": i.precio_transfer,
             "es_producto": i.es_producto, "es_comision": bool(i.es_comision),
             "es_depilacion": bool(i.es_depilacion),
             "comision_pct": i.comision_pct, "duracion_min": i.duracion_min} for i in q]

@app.get("/api/catalogo")
def catalogo(de: str = "pelu", _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Todo el catálogo activo de una sola vez (para buscador y agrupado en Facturación).

    `de`: "pelu" (el default, sin depilación) lo usa Facturar, "depi" la pantalla
    de depilación y "todo" la agenda, que anota turnos de cualquier cosa.
    """
    q = (db.query(models.Item).filter(models.Item.activo == True)
           .order_by(models.Item.categoria, models.Item.nombre))
    if de == "depi": q = q.filter(models.Item.es_depilacion == True)
    elif de != "todo": q = q.filter(_no_depi(models.Item.es_depilacion))
    # es_comision viaja para que facturar pueda armar la pastilla "A comisión",
    # que junta los trabajos que se le pagan a quien los hace sin importar en qué
    # categoría estén. No cambia ningún precio: es otra forma de encontrarlos.
    return [{"id": i.id, "nombre": i.nombre, "precio": i.precio, "precio_transfer": i.precio_transfer,
             "categoria": i.categoria, "es_producto": i.es_producto,
             "es_comision": bool(i.es_comision),
             "es_depilacion": bool(i.es_depilacion)} for i in q]

@app.get("/api/config")
def config(user = Depends(usuario_actual), db: Session = Depends(get_db)):
    formas = [f.nombre for f in db.query(models.FormaPago).filter(models.FormaPago.activo == True)]
    # Al empleado, tipos_visibles le saca los privados: este es el desplegable de
    # facturar y es justo donde leería "Alquiler" y ataría cabos. A la dueña se
    # los devuelve, y primero, que son los que carga ella.
    tipos = [t.nombre for t in tipos_visibles(db, user)]
    alias = [a.nombre for a in db.query(models.Alias).filter(models.Alias.activo == True)]
    return {"formas_pago": formas, "tipos_egreso": tipos, "alias": alias,
            "negocio": NEGOCIO,
            "pago_ayudante": pago_ayudante(db),
            "depi_a_cargo": depi_por_defecto(db),
            # Desde qué día cuentan los sueldos. Viaja con la config y no con el
            # resumen de una empleada: es uno solo para todas, y así la pantalla
            # lo puede mostrar aunque justo nadie tenga nada pendiente.
            "sueldos_arranque": arranque_sueldos(db),
            "tipos_privados": [t.nombre for t in db.query(models.TipoEgreso).filter(
                models.TipoEgreso.activo == True, models.TipoEgreso.privado == True)] if es_dueno(user) else []}

@app.put("/api/config/fondo-caja")
def set_fondo(datos: FondoIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    iso = (datos.fecha or hoy_argentina().isoformat())[:10]
    f = db.query(models.FondoCaja).filter(models.FondoCaja.fecha == iso).first()
    if not f:
        f = models.FondoCaja(fecha=iso); db.add(f)
    f.monto = datos.valor
    db.commit()
    return {"ok": True}

# precios transferencia

@app.post("/api/admin/recalcular-transfer")
def recalcular_transfer(_ = Depends(solo_dueno), db: Session = Depends(get_db)):
    items = db.query(models.Item).all()
    for it in items:
        it.precio_transfer = calcular_transfer(it.precio)
    db.commit()
    return {"recalculados": len(items)}

# tipos de egreso
# El tipo con el que el cierre anota el sueldo en la caja. Queda guardado en
# config la primera vez: si un cierre dice "Sueldo" y el siguiente "Sueldos", la
# caja muestra dos renglones para lo mismo.
CLAVE_TIPO_SUELDO = "tipo_egreso_sueldo"
TIPO_SUELDO_DEFECTO = "Sueldo"

def nombre_tipo_sueldo(db) -> str:
    fila = db.query(models.Config).filter_by(clave=CLAVE_TIPO_SUELDO).first()
    return fila.valor if fila and fila.valor else TIPO_SUELDO_DEFECTO

def tipo_de_sueldo(db):
    """El tipo con el que se anota un sueldo, buscándolo o creándolo.

    No crea uno nuevo si ya hay alguno que sirva: al lado del "Sueldo" que la
    dueña venía usando a mano, los sueldos quedarían partidos en dos renglones
    de la caja. Si no hay ninguno se crea privado.
    """
    fila = db.query(models.Config).filter_by(clave=CLAVE_TIPO_SUELDO).first()
    if fila and fila.valor:
        t = db.query(models.TipoEgreso).filter(models.TipoEgreso.nombre == fila.valor).first()
    else:
        t = (db.query(models.TipoEgreso)
               .filter(func.lower(models.TipoEgreso.nombre).in_(("sueldo", "sueldos")))
               .order_by(models.TipoEgreso.id).first())
    if not t:
        t = models.TipoEgreso(nombre=TIPO_SUELDO_DEFECTO, privado=True)
        db.add(t); db.flush()
    elif not t.activo:
        # Si lo habían dado de baja vuelve: el egreso se va a anotar con ese
        # nombre igual, y un tipo inactivo lo dejaría fuera de la lista donde se
        # lo va a ir a buscar.
        t.activo = True
    # Privado sí o sí: mientras no lo sea, "Sueldo" le aparece al empleado en el
    # desplegable de egresos y ahí ya se deduce lo que se quiso esconder. No toca
    # nada hacia atrás, que cada egreso guarda su propia marca.
    t.privado = True
    if fila: fila.valor = t.nombre
    else: db.add(models.Config(clave=CLAVE_TIPO_SUELDO, valor=t.nombre))
    return t

def tipos_visibles(db, user):
    """Los tipos de egreso que le corresponde ver a quien pregunta.

    Un tipo marcado privado ("Alquiler", "Sueldo") no se le ofrece al empleado:
    ni en el desplegable de facturar ni en la lista de Admin. Si lo viera, el
    dato que se quiso esconder se deduce igual del nombre del tipo.
    """
    q = db.query(models.TipoEgreso).filter(models.TipoEgreso.activo == True)
    if not es_dueno(user):
        q = q.filter(_no_privado(models.TipoEgreso.privado))
        return q.order_by(models.TipoEgreso.id).all()
    # A la dueña le van primero los privados. Son los suyos —alquiler, sueldos—
    # y los carga ella; los comunes ya los tiene a mano el resto del día. El
    # empleado no llega acá: para él la lista no tiene privados que ordenar.
    return q.order_by(models.TipoEgreso.privado.desc(), models.TipoEgreso.id).all()

@app.get("/api/tipos-egreso")
def listar_tipos(user = Depends(usuario_actual), db: Session = Depends(get_db)):
    fijo = nombre_tipo_sueldo(db)
    return [{"id": t.id, "nombre": t.nombre, "privado": bool(t.privado),
             "fijo": t.nombre == fijo}
            for t in tipos_visibles(db, user)]

@app.post("/api/tipos-egreso")
def crear_tipo(t: TipoEgresoIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    existe = db.query(models.TipoEgreso).filter(models.TipoEgreso.nombre == t.nombre.strip()).first()
    if existe:
        # Si el empleado tipeó justo el nombre de un tipo privado, se lo trata
        # como uno cualquiera: NO se le devuelve que existe ni se lo reactiva a
        # escondidas, pero tampoco se le rebota, que sería confirmarle que está.
        if existe.privado and not es_dueno(user):
            return {"id": existe.id}
        existe.activo = True; db.commit(); return {"id": existe.id}
    # Se puede crear ya marcado privado, para no tener que cargarlo y después
    # acordarse de tildarlo. Solo la dueña: el empleado no crea nada privado.
    nuevo = models.TipoEgreso(nombre=t.nombre.strip(), privado=bool(t.privado) and es_dueno(user))
    db.add(nuevo); db.commit(); db.refresh(nuevo); return {"id": nuevo.id}

@app.put("/api/tipos-egreso/{tipo_id}")
def editar_tipo(tipo_id: int, cambios: TipoEgresoEdit, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    t = db.get(models.TipoEgreso, tipo_id)
    if not t or (t.privado and not es_dueno(user)): raise HTTPException(404, "Tipo no existe")
    # Mismo motivo que "Efectivo" en las formas de pago: el cierre de sueldo
    # escribe ese nombre exacto en el egreso que anota. Con dos nombres para lo
    # mismo, la caja muestra los sueldos partidos en dos renglones.
    if t.nombre == nombre_tipo_sueldo(db) and cambios.nombre is not None and cambios.nombre.strip() != t.nombre:
        raise HTTPException(400, f'"{t.nombre}" no se puede renombrar: los cierres de sueldo anotan el egreso con ese nombre.')
    if cambios.nombre is not None:
        nombre = cambios.nombre.strip()
        if not nombre: raise HTTPException(400, "Falta el nombre")
        otro = db.query(models.TipoEgreso).filter(models.TipoEgreso.nombre == nombre,
                                                  models.TipoEgreso.id != tipo_id).first()
        if otro: raise HTTPException(400, "Ya hay un tipo de egreso con ese nombre")
        # Arrastra: es una clasificación, no lo que se le dijo a nadie.
        _renombrar_en(db, models.Egreso.tipo, t.nombre, nombre)
        t.nombre = nombre
    # La marca de privado sigue siendo solo de la dueña, aunque el nombre lo
    # pueda cambiar cualquiera.
    if cambios.privado is not None and es_dueno(user): t.privado = cambios.privado
    db.commit(); return {"ok": True, "privado": bool(t.privado)}

@app.delete("/api/tipos-egreso/{tipo_id}")
def borrar_tipo(tipo_id: int, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    t = db.get(models.TipoEgreso, tipo_id)
    if not t: raise HTTPException(404, "Tipo no existe")
    if t.privado and not es_dueno(user): raise HTTPException(404, "Tipo no existe")
    if t.nombre == nombre_tipo_sueldo(db):
        raise HTTPException(400, f'"{t.nombre}" no se borra: es el tipo con el que se anotan los sueldos al cerrar.')
    t.activo = False; db.commit(); return {"ok": True}

# usuarios
@app.get("/api/usuarios")
def listar_usuarios(_ = Depends(solo_dueno), db: Session = Depends(get_db)):
    return [{"id": u.id, "usuario": u.usuario, "rol": u.rol} for u in db.query(models.Usuario).all()]

@app.delete("/api/usuarios/{uid}")
def borrar_usuario(uid: int, user = Depends(solo_dueno), db: Session = Depends(get_db)):
    u = db.get(models.Usuario, uid)
    if not u: raise HTTPException(404, "Usuario no existe")
    if u.usuario == user["usuario"]:
        raise HTTPException(400, "No podés borrarte a vos mismo")
    db.delete(u); db.commit(); return {"ok": True}

@app.put("/api/usuarios/{uid}")
def editar_usuario(uid: int, cambios: UsuarioEdit, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    u = db.get(models.Usuario, uid)
    if not u: raise HTTPException(404, "Usuario no existe")
    if cambios.usuario is not None:
        otro = db.query(models.Usuario).filter(models.Usuario.usuario == cambios.usuario.strip(),
                                               models.Usuario.id != uid).first()
        if otro: raise HTTPException(400, "Ese nombre de usuario ya existe")
        u.usuario = cambios.usuario.strip()
    if cambios.rol is not None and cambios.rol != u.rol:
        _chequear_rol_libre(db, cambios.rol, salvo_id=uid)
        u.rol = cambios.rol
    if cambios.password:
        _validar_password(cambios.password)
        u.salt = auth.nuevo_salt(); u.hash = auth.hash_password(cambios.password, u.salt)
    db.commit(); return {"ok": True}

# alias de transferencia
# ---------- sueldos ----------

# El porcentaje vive en config y no en el código: cambiarlo no puede depender de
# un deploy. 40 es lo acordado hoy.
COMISION_PCT_DEFECTO = 40

def _cfg_int(db, clave, defecto=0) -> int:
    fila = db.query(models.Config).filter_by(clave=clave).first()
    try:
        return int(fila.valor) if fila else defecto
    except (TypeError, ValueError):
        return defecto

# Los dos generales de antes. Solo los lee la migración que los pasa a cada una.
def valor_hora(db) -> int:
    return _cfg_int(db, "valor_hora", 0)

def comision_pct(db) -> int:
    return _cfg_int(db, "comision_pct", COMISION_PCT_DEFECTO)

def arranque_sueldos(db) -> str | None:
    """Desde qué día cuentan los sueldos, o None si desde siempre.

    El borrón y cuenta nueva de lo que se pagó a mano antes de la app. No borra
    nada, así que correr el corte para atrás devuelve lo que dejó afuera. Mira
    la fecha del SERVICIO, no cuándo se anotó.
    """
    fila = db.query(models.Config).filter_by(clave="sueldos_arranque").first()
    valor = (fila.valor or "")[:10] if fila else ""
    try:
        date.fromisoformat(valor); return valor
    except ValueError:
        return None

def depi_por_defecto(db) -> str | None:
    """Quién lleva el día de depilación cuando nadie lo eligió para ese día.

    Decirlo una vez saca la cuenta de que se acuerde de ponerse como peluquera en
    los tickets. Se guarda el NOMBRE y no el id, que es con lo que el comprobante
    guarda al peluquero.
    """
    fila = db.query(models.Config).filter_by(clave="depi_a_cargo").first()
    return (fila.valor or "").strip() or None if fila else None

def pago_ayudante(db) -> int:
    """Lo que se le paga a la ayudante por un día de depilación.

    Es un número fijo y no un porcentaje: la ayudante cobra por el día, no por lo
    que se facture. Lo pone la dueña y viene puesto en la tarjeta del día; ahí
    se puede cambiar para ese día suelto, y el cambio queda escrito en el egreso.
    """
    return _cfg_int(db, "pago_ayudante", 0)

def vh_de(empleado) -> int:
    """Lo que cobra la hora esta persona. Sin valor puesto, cero: no se le inventa uno."""
    return (getattr(empleado, "valor_hora", None) or 0) if empleado else 0

def pct_de(item) -> int:
    """El porcentaje de comisión de un servicio. Sin la marca de comisión, nada."""
    if not item or not getattr(item, "es_comision", False): return 0
    return getattr(item, "comision_pct", None) or 0

def base_suelto(t, item) -> int:
    """La base de un trabajo sin comprobante: el precio efectivo del ítem por la
    cantidad. Mismo criterio que los que vienen de una línea, pero sin ajuste:
    no hubo comprobante donde ajustar nada."""
    return (item.precio or 0) * (t.cantidad or 1)

def base_comision(linea, comp=None) -> int:
    """Sobre cuánta plata se calcula la comisión de una línea.

    Lo que la clienta terminó pagando por ESE trabajo: precio efectivo, con el
    ajuste de la línea y el descuento del comprobante. La diferencia entre las
    dos listas NO baja la base: no es un descuento que se le hizo a nadie.
    """
    unidad = precio_con_ajuste(linea.precio_efectivo or 0,
                               linea.ajuste_pct, linea.ajuste_monto)
    base = unidad * (linea.cantidad or 1)
    pct = (comp.descuento_pct or 0) if comp is not None else 0
    return base - round(base * pct / 100) if pct else base

def comision_de(linea, pct: int, comp=None) -> int:
    return round(base_comision(linea, comp) * pct / 100)

def lineas_a_comision_pendientes(db, empleado):
    """Las líneas a comisión de esa empleada que todavía no se pagaron.

    Pendiente no es "de esta semana" sino "no está en ninguna liquidación": algo
    cargado tarde entra igual en el próximo cierre. El corte de arranque es solo
    para el primero, que si no entra toda la historia del local.
    """
    desde = db.query(models.Config).filter_by(clave="sueldos_desde").first()
    # El isnot(None) es imprescindible: los trabajos sueltos tienen linea_id en
    # NULL y en SQL `x NOT IN (1, 2, NULL)` no es verdadero NUNCA. Sin él, un
    # suelto pagado deja a todas sin ninguna comisión pendiente.
    ya = db.query(models.TrabajoComision.linea_id).filter(
        models.TrabajoComision.liquidacion_id.isnot(None),
        models.TrabajoComision.linea_id.isnot(None))
    q = (db.query(models.ComprobanteLinea, models.Comprobante, models.Item)
           .join(models.Comprobante, models.ComprobanteLinea.comprobante_id == models.Comprobante.id)
           .join(models.Item, models.ComprobanteLinea.item_id == models.Item.id)
           .filter(models.Comprobante.activo == True,
                   models.Comprobante.tipo == "ticket",
                   models.Comprobante.peluquero == empleado.nombre,
                   models.Item.es_comision == True,
                   # La depilación se reparte mitad y mitad, así que pagarla
                   # también por comisión sería pagar dos veces. Se filtra la
                   # LÍNEA y no el día: la peluquería de ese día cobra igual.
                   _no_depi(models.ComprobanteLinea.es_depilacion),
                   models.ComprobanteLinea.id.notin_(ya)))
    if desde and desde.valor:
        # El corte mira CUÁNDO SE ANOTÓ, no la fecha del servicio. Si mirara la
        # fecha del servicio, un trabajo de ayer anotado hoy —que es trabajo
        # nuevo, hecho con la función ya prendida— quedaría afuera para siempre y
        # nadie se enteraría. Los viejos igual quedan afuera: se anotaron antes.
        anotado = func.coalesce(models.Comprobante.cargado, models.Comprobante.fecha)
        q = q.filter(anotado >= datetime.fromisoformat(desde.valor))
    # El otro corte, el del borrón y cuenta nueva. Este SÍ mira el día del
    # servicio: "arrancamos de cero el sábado" quiere decir que el trabajo del
    # jueves anterior no entra, se haya anotado cuando se haya anotado.
    arranque = arranque_sueldos(db)
    if arranque:
        q = q.filter(models.Comprobante.fecha >= _rango_dia(date.fromisoformat(arranque))[0])
    return q.order_by(models.Comprobante.fecha).all()

def ciclo_de(f: date) -> tuple[date, date]:
    """A qué semana de pago pertenece un día: de sábado a viernes.

    Ojo con el `dow + 2`: el ciclo ARRANCA el sábado, que con weekday() cae
    después del viernes en el número pero antes en el ciclo.
    """
    dow = f.weekday()                                  # 0=lunes … 5=sábado, 6=domingo
    if dow == 5: return f, f + timedelta(days=6)       # sábado: arranca la semana
    if dow == 6: return f - timedelta(days=1), f + timedelta(days=5)   # domingo: sigue al sábado
    ini = f - timedelta(days=dow + 2)                  # martes..viernes → el sábado anterior
    return ini, ini + timedelta(days=6)                # y su viernes

def lineas_de_sesion(db, sesion_id: int):
    """Las líneas de depilación facturadas en esa sesión, con su comprobante."""
    return (db.query(models.ComprobanteLinea, models.Comprobante)
              .join(models.Comprobante,
                    models.ComprobanteLinea.comprobante_id == models.Comprobante.id)
              .filter(models.Comprobante.sesion_id == sesion_id,
                      models.Comprobante.activo == True,
                      models.Comprobante.tipo == "ticket",
                      models.ComprobanteLinea.es_depilacion == True)
              .all())

def sesion_actual(db):
    """La sesión de depilación abierta, o None.

    La más reciente si quedara más de una: la migración dejó abierta cada
    jornada vieja que no se había pagado, y esa plata se sigue debiendo.
    """
    return (db.query(models.SesionDepilacion)
              .filter(models.SesionDepilacion.cerrada.is_(None))
              .order_by(models.SesionDepilacion.abierta.desc(),
                        models.SesionDepilacion.id.desc()).first())

def abrir_sesion(db, empleado_id: int | None = None):
    """Abre una sesión de depilación. Sin empleada, la puesta por defecto en Admin."""
    if empleado_id is None:
        nombre = depi_por_defecto(db)
        emp = (db.query(models.Empleado).filter(models.Empleado.nombre == nombre).first()
               if nombre else None)
        empleado_id = emp.id if emp else None
    n = (db.query(func.coalesce(func.max(models.SesionDepilacion.numero), 0)).scalar() or 0) + 1
    ses = models.SesionDepilacion(numero=n, empleado_id=empleado_id)
    db.add(ses); db.flush()
    return ses

def sesion_para_cobrar(db):
    """Dónde cae lo que se factura o se gasta ahora. Si no hay ninguna, se abre.

    Nunca frena: un cobro no se puede caer porque nadie apretó "Abrir sesión", y
    la máquina se paga antes de atender a la primera. Se abre con la que lleva la
    depilación en Admin, y si no era ella se cambia desde la pantalla.
    """
    return sesion_actual(db) or abrir_sesion(db)

def dias_de_sesion(db, sesion_id: int) -> list[str]:
    """Los días argentinos que tocó una sesión, por lo facturado y lo gastado."""
    dias = {hora_argentina(f).date().isoformat() for (f,) in
            db.query(models.Comprobante.fecha).filter(
                models.Comprobante.sesion_id == sesion_id,
                models.Comprobante.activo == True).distinct()}
    dias |= {hora_argentina(f).date().isoformat() for (f,) in
             db.query(models.Egreso.fecha).filter(
                 models.Egreso.sesion_id == sesion_id).distinct()}
    return sorted(dias)

def empleada_del_dia(db, f: date) -> str | None:
    """De quién era un día de depilación, para la migración a sesiones.

    La que más facturó ese día, y tiene que dar UNA sola: el reparto es entero.
    Queda solo para la migración, que es la regla con la que se liquidó lo
    viejo; para lo nuevo se elige al abrir la sesión.
    """
    # Si al abrir el día se eligió quién lo lleva, manda eso. Deducirlo de quién
    # facturó más alcanza para el día que nadie marcó, pero el día que la que
    # lo lleva se olvide de ponerse como peluquera en los tickets, el reparto se
    # lo lleva la que la ayudó y nadie entiende por qué.
    elegida = db.query(models.ExcepcionHorario.a_cargo).filter(
        models.ExcepcionHorario.fecha == f.isoformat(),
        models.ExcepcionHorario.a_cargo.isnot(None)).first()
    if elegida: return elegida[0]
    # Y si hay una puesta por defecto en Admin, esa: en el local la depilación la
    # lleva siempre la misma, y deducirla de quién facturó más es el último
    # recurso, no el primero.
    por_defecto = depi_por_defecto(db)
    if por_defecto: return por_defecto
    ini, fin = _rango_dia(f)
    comps = db.query(models.Comprobante).filter(
        models.Comprobante.fecha >= ini, models.Comprobante.fecha < fin,
        models.Comprobante.activo == True, models.Comprobante.tipo == "ticket",
        models.Comprobante.peluquero.isnot(None)).all()
    if not comps: return None
    por_comp = pagos_por_comprobante(db, comps)
    por_nombre = {}
    for c in comps:
        por_nombre[c.peluquero] = (por_nombre.get(c.peluquero, 0)
                                   + estado_comprobante(db, c, por_comp)["total_final"])
    # El nombre y no el id: es con lo que el comprobante guarda al peluquero, y
    # un nombre que ya no esté en la lista de empleadas tiene que quedar afuera
    # igual, no volverse "de cualquiera".
    return max(por_nombre, key=lambda n: (por_nombre[n], n))

def base_lista(linea, comp=None) -> int:
    """Lo mismo que base_comision() pero en la lista de transferencia."""
    unidad = precio_con_ajuste(linea.precio_unit or 0, linea.ajuste_pct, linea.ajuste_monto)
    base = unidad * (linea.cantidad or 1)
    pct = (comp.descuento_pct or 0) if comp is not None else 0
    return base - round(base * pct / 100) if pct else base

def base_facturada(linea, comp) -> int:
    """Lo que la línea facturó, en la lista con la que se cobró el comprobante.

    Es la base del reparto de la depilación: la que pagó por transferencia dejó
    esos pesos en el local, no los de la lista de efectivo. NO es base_comision(),
    que se paga siempre en efectivo.
    """
    return base_comision(linea, comp) if comp.forma_pago == "efectivo" else base_lista(linea, comp)

def valor_de_senas(pagos_por_comp) -> dict:
    """{id del abono: lo que esa seña vale en el ticket}: la plata que entró.

    Sin descuento es lo mismo que dice el papel. Las viejas en efectivo, cobradas
    con el 10% menos, cuentan lo que entró y no se les suma nada.
    """
    return {p.id: p.monto for pagos in pagos_por_comp.values() for p in pagos if p.sena_id}

def diferencia_de_senas(pagos_por_comp) -> int:
    """Lo que las señas valen en el ticket de más o de menos respecto de lo que taparon.

    El ticket se cuenta en su lista, pero una seña de $7.000 en un ticket cobrado
    en efectivo tapa $6.300 y el papel dice $7.000. Solo las señas: se aplican al
    crear el ticket, así que no mueven la cuenta de una sesión ya cerrada.
    """
    valor = valor_de_senas(pagos_por_comp)
    return sum(valor[p.id] - (p.saldado if p.saldado is not None else p.monto)
               for pagos in pagos_por_comp.values() for p in pagos if p.id in valor)

def cuenta_depilacion(db, ses) -> dict:
    """El reparto de la sesión: todo lo facturado − los gastos, mitad y mitad.

    La unidad es la SESIÓN y no el día: con el día los gastos cargados juntos
    caen sobre uno solo y la máquina no se la descuenta nadie. La base son las
    LÍNEAS, por lo FACTURADO y en la lista con la que se cobró.
    """
    filas = lineas_de_sesion(db, ses.id)
    # `reparto_efectivo` lo llevan las sesiones que ya estaban pagadas cuando el
    # reparto pasó a contar todo lo facturado: se siguen contando como se
    # liquidaron. No se mira si tiene cierres, que eso haría que la cuenta
    # cambiara justo al cobrarla.
    cuanto = base_comision if ses.reparto_efectivo else base_facturada
    base = sum(cuanto(l, c) for l, c in filas)

    comps = list({c.id: c for _, c in filas}.values())
    por_comp = pagos_por_comprobante(db, comps)
    estados = [estado_comprobante(db, c, por_comp) for c in comps]
    if not ses.reparto_efectivo:
        base += diferencia_de_senas(por_comp)

    # Lo que falta cobrar de los tickets que tienen depilación. No baja el
    # reparto —el reparto es del trabajo hecho— pero hay que decirlo: es plata
    # que la empleada ya cobró y el local todavía no.
    falta_cobrar = sum(max(e["saldo"], 0) for e in estados)

    # Los gastos de ESTA sesión, los que se cargan desde su pantalla. No los
    # egresos del día: un gasto de peluquería le bajaría la mitad a quien lleva
    # la depilación, y el alquiler del local ni hablar.
    egresos = db.query(models.Egreso).filter(
        models.Egreso.sesion_id == ses.id,
        _no_privado(models.Egreso.privado)).order_by(models.Egreso.fecha).all()
    gastos = sum(e.monto or 0 for e in egresos)

    resto = base - gastos
    # La mitad impar le queda al salón: repartir un peso de más a cada lado no
    # cierra, y el salón es el que puede absorberlo sin que a nadie le falte.
    parte = resto // 2 if resto > 0 else 0
    return {
        "base": base,
        "gastos": gastos, "resto": resto, "falta_cobrar": falta_cobrar,
        "parte_empleada": parte, "parte_salon": resto - parte,
        "trabajos": len(filas), "comprobantes": len(comps),
        # Lo que viene puesto en el renglón de la ayudante, que es fijo. La
        # máquina no: se alquila por jornada, y un día de pocas horas sale menos,
        # así que el renglón está pero el número se pone cada vez.
        "pago_ayudante": pago_ayudante(db),
        "egresos_detalle": [{"id": e.id, "numero": e.numero, "tipo": e.tipo,
                             "concepto": e.concepto, "monto": e.monto or 0,
                             "fecha": hora_argentina(e.fecha).date().isoformat(),
                             "ayudante": bool(e.ayudante), "maquina": bool(e.maquina),
                             "empleado_id": e.empleado_id, "forma_pago": e.forma_pago,
                             "notas": e.notas} for e in egresos],
    }

MARCA_SESIONES = "migro_sesiones_depi"

def migrar_dias_a_sesiones():
    """Cada día de depilación que ya estaba pasa a ser una sesión de un día.

    Lo viejo se liquidó por día, así que agrupado así ningún número cambia. Todas
    quedan CERRADAS, pagadas o no, o lo que se facture mañana cae adentro de un
    día de hace tres meses. Con marca en config para que corra UNA vez.
    """
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA_SESIONES).first(): return
        dias = {}
        def dia_de(f): return hora_argentina(f).date().isoformat()
        for c in db.query(models.Comprobante).filter(
                models.Comprobante.depilacion == True,
                models.Comprobante.sesion_id.is_(None)).all():
            dias.setdefault(dia_de(c.fecha), {"comps": [], "egresos": []})["comps"].append(c)
        for e in db.query(models.Egreso).filter(
                models.Egreso.depilacion == True,
                models.Egreso.sesion_id.is_(None)).all():
            dias.setdefault(dia_de(e.fecha), {"comps": [], "egresos": []})["egresos"].append(e)

        def cierres_de(iso):
            return db.query(models.Liquidacion).filter(
                models.Liquidacion.depilacion == True,
                models.Liquidacion.desde == iso).all()

        # La jornada que están trabajando AHORA no se parte: los días seguidos
        # sin pagar que terminan hoy o ayer son una sola sesión, y queda abierta.
        # Partida en dos, la máquina caería sobre uno solo de los días.
        hoy = hoy_argentina()
        ordenados = sorted(dias)
        cola = []
        for iso in reversed(ordenados):
            f = date.fromisoformat(iso)
            if cierres_de(iso): break                    # un día ya pagado corta
            if not cola:
                if (hoy - f).days > 1: break             # la cola termina hoy o ayer
            elif (date.fromisoformat(cola[-1]) - f).days != 1:
                break                                    # y son días seguidos
            cola.append(iso)
        cola.reverse()

        n = db.query(func.coalesce(func.max(models.SesionDepilacion.numero), 0)).scalar() or 0
        def crear(isos, abierta_asi):
            nonlocal n
            f0 = date.fromisoformat(isos[0])
            nombre = empleada_del_dia(db, f0)
            emp = (db.query(models.Empleado).filter(models.Empleado.nombre == nombre).first()
                   if nombre else None)
            n += 1
            cierres = [l for iso in isos for l in cierres_de(iso)]
            ses = models.SesionDepilacion(
                numero=n, empleado_id=emp.id if emp else None,
                abierta=_rango_dia(f0)[0],
                cerrada=None if abierta_asi else max(
                    (l.cerrada for l in cierres if l.cerrada),
                    default=_rango_dia(date.fromisoformat(isos[-1]))[1]))
            db.add(ses); db.flush()
            for iso in isos:
                for c in dias[iso]["comps"]: c.sesion_id = ses.id
                for e in dias[iso]["egresos"]: e.sesion_id = ses.id
            for l in cierres: l.sesion_id = ses.id

        for iso in ordenados:
            if iso in cola: continue
            crear([iso], False)
        if cola: crear(cola, True)
        db.add(models.Config(clave=MARCA_SESIONES, valor=str(len(dias))))
        db.commit()
        if dias: print(f"Depilación: {len(dias)} días pasados a sesiones.")

MARCA_REPARTO = "reparto_por_lo_facturado"

def migrar_reparto_de_lo_pagado():
    """Las sesiones que ya se habían pagado se siguen contando en efectivo.

    Una cuenta ya cobrada no se vuelve a calcular con otra fórmula: una sesión
    vieja con tickets por transferencia aparecería debiendo plata sola. Se marca
    UNA vez; lo que se liquide de acá en adelante nace con la regla nueva.
    """
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA_REPARTO).first(): return
        pagadas = {l.sesion_id for l in db.query(models.Liquidacion).filter(
            models.Liquidacion.sesion_id.isnot(None)).all()}
        if pagadas:
            for ses in db.query(models.SesionDepilacion).filter(
                    models.SesionDepilacion.id.in_(pagadas)).all():
                ses.reparto_efectivo = True
        db.add(models.Config(clave=MARCA_REPARTO, valor=str(len(pagadas))))
        db.commit()
        if pagadas: print(f"Depilación: {len(pagadas)} sesiones ya pagadas se siguen repartiendo en efectivo.")

MARCA_CIERRES_SENAS = "cierres_con_senas_como_entraron"

def corregir_cierres_por_senas(db) -> int:
    """Pone el último cierre de cada sesión pagada en lo que se pagó de verdad.

    Las señas se contaban con lo que taparon y no con lo que dice el ticket, y en
    el local la cuenta se hacía a mano: lo que salió del cajón es la cuenta bien
    hecha. Se corre solo lo que mueven las señas, en la liquidación y en su egreso,
    y queda anotado en las correcciones de la sesión. No hace commit.
    """
    corregidas = 0
    for ses in db.query(models.SesionDepilacion).all():
        cierres = cierres_de_sesion(db, ses.id)
        if ses.reparto_efectivo or not cierres: continue
        comps = list({c.id: c for _, c in lineas_de_sesion(db, ses.id)}.values())
        dif = diferencia_de_senas(pagos_por_comprobante(db, comps))
        if not dif: continue
        q = cuenta_depilacion(db, ses)
        resto_viejo = q["base"] - dif - q["gastos"]
        parte_vieja = resto_viejo // 2 if resto_viejo > 0 else 0
        delta = q["parte_empleada"] - parte_vieja
        if not delta: continue
        ultimo = cierres[-1]
        antes = ultimo.total or 0
        ultimo.total = antes + delta
        ultimo.recaudado = (ultimo.recaudado or 0) + dif
        if ultimo.egreso: ultimo.egreso.monto = (ultimo.egreso.monto or 0) + delta
        cuando = hora_argentina(ultimo.cerrada).strftime("%d/%m") if ultimo.cerrada else "último"
        db.add(models.CorreccionSesion(
            sesion_id=ses.id, usuario="sistema", parte_antes=parte_vieja,
            parte_despues=q["parte_empleada"],
            detalle=(f"Las señas se cuentan como dice el ticket: el cierre del {cuando} "
                     f"pasa de {_pesos(antes)} a {_pesos(ultimo.total)}")))
        corregidas += 1
    return corregidas

def migrar_cierres_por_senas():
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA_CIERRES_SENAS).first(): return
        n = corregir_cierres_por_senas(db)
        db.add(models.Config(clave=MARCA_CIERRES_SENAS, valor=str(n)))
        db.commit()
        if n: print(f"Depilación: {n} cierres corregidos por señas contadas con lo que trajeron.")

MARCA_SENAS_DESCUENTO = "senas_efectivo_con_descuento"

def marcar_senas_con_descuento():
    """Las señas en efectivo que ya estaban se cobraron con el 10% menos.

    Siguen valiendo lo que se le dijo a la clienta. UNA vez: las que se tomen
    después se cobran enteras y no llevan la marca.
    """
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA_SENAS_DESCUENTO).first(): return
        n = (db.query(models.Sena).filter(models.Sena.forma_pago == "Efectivo")
               .update({"con_descuento": True}, synchronize_session=False))
        db.add(models.Config(clave=MARCA_SENAS_DESCUENTO, valor=str(n)))
        db.commit()

MARCA_SIN_GENERALES = "sueldos_sin_generales"

def pasar_generales(db) -> str:
    """El valor hora general pasa a cada empleada y la comisión general a cada servicio.

    Ningún número cambia: cada una cobra lo que cobraba. Cobra sueldo la que tenía
    código o ya había cobrado alguno. No hace commit.
    """
    vh, pct = valor_hora(db), comision_pct(db)
    cobraron = {i for (i,) in db.query(models.Liquidacion.empleado_id).filter(
        _no_depi(models.Liquidacion.depilacion)).distinct()}
    for e in db.query(models.Empleado).all():
        if e.cobra_sueldo is None:
            e.cobra_sueldo = bool(e.pin_hash) or e.id in cobraron
        if e.cobra_sueldo and e.valor_hora is None and vh:
            e.valor_hora = vh
    n = (db.query(models.Item).filter(models.Item.es_comision == True,
                                      models.Item.comision_pct.is_(None))
           .update({"comision_pct": pct}, synchronize_session=False))
    return f"vh={vh} pct={pct} items={n}"

def migrar_sin_generales():
    """UNA vez: sin la marca, cada arranque le volvería a poner el general a la que
    la dueña dejó sin valor a propósito."""
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA_SIN_GENERALES).first(): return
        db.add(models.Config(clave=MARCA_SIN_GENERALES, valor=pasar_generales(db)))
        db.commit()

try:
    migrar_sin_generales()
except Exception as _e:
    print('Aviso: no se pudieron pasar los valores generales:', _e)

MARCA_DURACION_A_MANO = "duracion_a_mano_desde"

def duracion_a_mano_desde(db) -> str | None:
    """Desde qué día cada trabajo lleva la duración que carga ella.

    Lo de antes sigue con la del catálogo: es con la que se venía contando, y
    pedirle de golpe la duración de dos semanas de trabajos frenaba el pago.
    """
    fila = db.query(models.Config).filter_by(clave=MARCA_DURACION_A_MANO).first()
    return fila.valor if fila else None

def migrar_duracion_a_mano():
    from sqlalchemy.orm import Session as _S
    with _S(engine) as db:
        if db.query(models.Config).filter_by(clave=MARCA_DURACION_A_MANO).first(): return
        db.add(models.Config(clave=MARCA_DURACION_A_MANO, valor=hoy_argentina().isoformat()))
        db.commit()

try:
    migrar_duracion_a_mano()
except Exception as _e:
    print('Aviso: no se pudo marcar la duración a mano:', _e)

try:
    marcar_senas_con_descuento()
except Exception as _e:
    print('Aviso: no se pudieron marcar las señas en efectivo:', _e)

try:
    migrar_dias_a_sesiones()
    migrar_reparto_de_lo_pagado()
except Exception as _e:
    print('Aviso: no se pudieron armar las sesiones de depilación:', _e)

def resumen_pendiente(db, empleado, hasta: date | None = None) -> dict:
    """Lo que se le debe a una empleada hasta un día, día por día.

    En vivo y no guardado: mientras está pendiente puede cambiar, y recién al
    pagar se saca la foto. Sin `hasta`, todo lo pendiente hasta hoy. Un trabajo
    SIN duración no suma, aparece marcado y frena el pago.
    """
    a_mano = duracion_a_mano_desde(db)
    def del_catalogo(item, cantidad, fecha):
        if not item or not a_mano or fecha >= a_mano: return 0
        return (item.duracion_min or 0) * (cantidad or 1)
    # La foto que se guarda al pagar sale de acá, así que lo pagado conserva el
    # valor con el que se pagó aunque después se le cambie.
    vh = vh_de(empleado)
    hoy = hoy_argentina()
    tope = min(hasta or hoy, hoy).isoformat()

    minutos_por_linea = dict(
        db.query(models.TrabajoComision.linea_id, models.TrabajoComision.minutos)
          .filter(models.TrabajoComision.empleado_id == empleado.id,
                  models.TrabajoComision.liquidacion_id.is_(None)).all())
    # El id del trabajo si ya existe, que es lo que la pantalla necesita para
    # guardar los minutos.
    id_por_linea = dict(
        db.query(models.TrabajoComision.linea_id, models.TrabajoComision.id)
          .filter(models.TrabajoComision.empleado_id == empleado.id,
                  models.TrabajoComision.linea_id.isnot(None),
                  models.TrabajoComision.liquidacion_id.is_(None)).all())

    trabajos = []
    for linea, comp, item in lineas_a_comision_pendientes(db, empleado):
        fecha = hora_argentina(comp.fecha).date().isoformat()
        if fecha > tope: continue
        pct_linea = pct_de(item)
        propios = minutos_por_linea.get(linea.id) or 0
        catalogo = del_catalogo(item, linea.cantidad, fecha)
        trabajos.append({
            "id": id_por_linea.get(linea.id), "linea_id": linea.id,
            "comprobante_id": comp.id, "numero": comp.numero,
            "pct": pct_linea,
            # Para que la pantalla pueda linkear a la cuenta del cliente. Sin
            # cliente_id no hay adónde ir: fue una venta de mostrador.
            "cliente_id": comp.cliente_id,
            "fecha": fecha,
            "nombre": linea.nombre, "cantidad": linea.cantidad,
            "base": base_comision(linea, comp), "comision": comision_de(linea, pct_linea, comp),
            "minutos": propios or catalogo, "minutos_propios": bool(propios),
            "duracion_catalogo": catalogo,
            "cliente": comp.cliente_nombre, "suelto": False})

    # Y los sueltos, que no tienen comprobante detrás.
    arranque = arranque_sueldos(db)
    q_sueltos = (db.query(models.TrabajoComision)
                   .filter(models.TrabajoComision.empleado_id == empleado.id,
                           models.TrabajoComision.linea_id.is_(None),
                           models.TrabajoComision.liquidacion_id.is_(None),
                           models.TrabajoComision.fecha <= tope))
    if arranque: q_sueltos = q_sueltos.filter(models.TrabajoComision.fecha >= arranque)
    for t in q_sueltos.order_by(models.TrabajoComision.fecha).all():
        item = db.get(models.Item, t.item_id) if t.item_id else None
        b = base_suelto(t, item) if item else 0
        p = pct_de(item)
        catalogo = del_catalogo(item, t.cantidad, t.fecha)
        trabajos.append({
            "id": t.id, "linea_id": None, "comprobante_id": None, "numero": None,
            "cliente_id": None, "fecha": t.fecha, "pct": p,
            "nombre": t.nombre or (item.nombre if item else "—"),
            "cantidad": t.cantidad or 1,
            "base": b, "comision": round(b * p / 100),
            "minutos": t.minutos or catalogo, "minutos_propios": bool(t.minutos),
            "duracion_catalogo": catalogo,
            "cliente": None, "suelto": True})

    q_horas = (db.query(models.HoraTrabajada)
                 .filter(models.HoraTrabajada.empleado_id == empleado.id,
                         models.HoraTrabajada.liquidacion_id.is_(None),
                         models.HoraTrabajada.fecha <= tope))
    if arranque: q_horas = q_horas.filter(models.HoraTrabajada.fecha >= arranque)
    horas = q_horas.order_by(models.HoraTrabajada.fecha).all()

    dias = {h.fecha: {"id": h.id, "fecha": h.fecha, "minutos": h.minutos or 0,
                      "tandas": tandas_de(h), "falta": bool(h.falta), "trabajos": []} for h in horas}
    for t in trabajos:
        f = t["fecha"]
        if not f: continue
        if f not in dias:
            dias[f] = {"id": None, "fecha": f, "minutos": 0, "tandas": [], "falta": False, "trabajos": []}
        dias[f]["trabajos"].append(t)

    # Los días desde el último pago están todos, aunque estén en blanco: es
    # donde ella carga sus horas, y el día que vino sin facturar nada necesita
    # dónde declararse. Los que no pasaron no, que un casillero de horas en un
    # día que no existe es plata. Y no más de dos semanas para atrás.
    ultimo = (db.query(func.max(models.Liquidacion.hasta))
                .filter(models.Liquidacion.empleado_id == empleado.id,
                        _no_depi(models.Liquidacion.depilacion)).scalar())
    # Sin ningún pago, desde el corte: con la semana en curso, cada sábado se
    # perdían de vista los días en blanco de la semana anterior, sin pagar.
    relleno = (date.fromisoformat(ultimo) + timedelta(days=1) if ultimo
               else date.fromisoformat(arranque) if arranque else ciclo_de(hoy)[0])
    f = max(relleno, hoy - timedelta(days=13))
    while f.isoformat() <= tope:
        iso = f.isoformat()
        if iso not in dias and not (arranque and iso < arranque):
            dias[iso] = {"id": None, "fecha": iso, "minutos": 0, "tandas": [], "falta": False, "trabajos": []}
        f += timedelta(days=1)

    # Días cuyas horas YA se pagaron. El día puede volver a aparecer con el
    # casillero vacío por un trabajo cargado tarde, y ahí no falta nada: sin
    # esta marca pide horas que es imposible poner y no se paga nunca.
    ya_pagadas = {f for (f,) in db.query(models.HoraTrabajada.fecha).filter(
        models.HoraTrabajada.empleado_id == empleado.id,
        models.HoraTrabajada.liquidacion_id.isnot(None)).distinct()}
    for f, d in dias.items():
        # Con la pelu cerrada no se espera a nadie: el día no pide horas, y abrirlo
        # es de ella y solo acá. Lo que abre la agenda es la depilación, que no va.
        d["cerrado"] = date.fromisoformat(f).weekday() in DIAS_CERRADO
        d["horas_pagadas"] = f in ya_pagadas and not d["minutos"]
        # Horas en un día sin ningún trabajo detrás. No está mal —se puede venir
        # a ordenar el local— pero es lo único que nadie puede cruzar contra un
        # comprobante, así que va marcado para que la dueña lo vea antes de pagar.
        d["sin_respaldo"] = bool(d["minutos"]) and not d["trabajos"]
        d["trabajos"].sort(key=lambda t: (t["numero"] or 0, t["id"] or 0))
        listos = [t for t in d["trabajos"] if t["minutos"] > 0]
        d["minutos_trabajos"] = sum(t["minutos"] for t in listos)
        # Las horas de los trabajos a comisión ya se pagan con la comisión, así
        # que se descuentan DEL MISMO DÍA. Nunca baja de cero: si declaró menos
        # horas que las que duraron sus trabajos, no se le descuenta plata por eso.
        d["minutos_pagados"] = max(d["minutos"] - d["minutos_trabajos"], 0) if d["minutos"] else 0
        d["horas"] = round(d["minutos_pagados"] * vh / 60)
        d["comisiones"] = sum(t["comision"] for t in listos)
        d["total"] = d["comisiones"] + d["horas"]

    lista = sorted(dias.values(), key=lambda d: d["fecha"])
    movs = movimientos_pendientes(db, empleado.id, tope)
    adelantos = sum(m["monto"] for m in movs if m["tipo"] == "adelanto")
    productos = sum(m["monto"] for m in movs if m["tipo"] == "producto")
    total_com = sum(d["comisiones"] for d in lista)
    total_horas = sum(d["horas"] for d in lista)
    con_algo = [d["fecha"] for d in lista if d["minutos"] or d["trabajos"]] + [m["fecha"] for m in movs]
    faltan = [t for d in lista for t in d["trabajos"] if not t["minutos"]]
    # El fijo se cobra por semana cerrada: cada viernes del período suma una.
    fijo_sem = (empleado.fijo_semanal or 0) if empleado.cobra_sueldo else 0
    viernes = []
    if fijo_sem:
        desde_pago = (date.fromisoformat(ultimo) + timedelta(days=1)).isoformat() if ultimo else ""
        f = date.fromisoformat(max(desde_pago, empleado.fijo_desde or "", arranque or "")
                               or relleno.isoformat())
        while f.isoformat() <= tope:
            if f.weekday() == 4: viernes.append(f.isoformat())
            f += timedelta(days=1)
    total_fijo = fijo_sem * len(viernes)
    return {
        "empleado": {"id": empleado.id, "nombre": empleado.nombre},
        "valor_hora": vh,
        "desde": min(con_algo) if con_algo else None,
        # Desde cuándo corre lo que se le debe: el día después del último pago,
        # o antes si se cargó algo tarde. Con nada pendiente también se dice.
        "inicio": min([max(relleno.isoformat(), arranque or "")] + con_algo),
        "hasta": tope,
        "dias": lista,
        "movimientos": movs,
        "total_comisiones": total_com, "total_horas": total_horas,
        "ganado": total_com + total_horas + total_fijo,
        "fijo_semanal": fijo_sem, "semanas_fijo": len(viernes), "total_fijo": total_fijo,
        "adelantos": adelantos, "productos": productos,
        "descuentos": adelantos + productos,
        "total": total_com + total_horas + total_fijo - adelantos - productos,
        "minutos_total": sum(d["minutos"] for d in lista),
        "minutos_comision": sum(d["minutos_trabajos"] for d in lista),
        "minutos_pagados": sum(d["minutos_pagados"] for d in lista),
        "trabajos": sum(1 for d in lista for t in d["trabajos"] if t["minutos"]),
        "sin_tiempo": len(faltan),
        "en_espera": sum(t["comision"] for t in faltan),
        # Frena el pago un día CON trabajos y sin horas: ese vino seguro, y en
        # cero se le paga la comisión sin las horas. Un día vacío es un día que
        # no vino y no frena nada.
        "dias_sin_horas": [d["fecha"] for d in lista if not d["minutos"] and d["trabajos"]
                           and not d["horas_pagadas"] and not d["cerrado"]],
        "sin_respaldo": sum(1 for d in lista if d["sin_respaldo"]),
        "vacio": not con_algo and not total_fijo,
        "hoy": hoy.isoformat(),
        "arranque": arranque,
    }

def movimientos_pendientes(db, empleado_id: int, tope: str) -> list[dict]:
    q = (db.query(models.MovimientoSueldo)
           .filter(models.MovimientoSueldo.empleado_id == empleado_id,
                   models.MovimientoSueldo.liquidacion_id.is_(None),
                   _no_privado(models.MovimientoSueldo.anulado),
                   models.MovimientoSueldo.fecha <= tope))
    return [mov_dict(m) for m in q.order_by(models.MovimientoSueldo.fecha, models.MovimientoSueldo.id)]

def mov_dict(m) -> dict:
    return {"id": m.id, "tipo": m.tipo, "fecha": m.fecha, "monto": m.monto,
            "forma_pago": m.forma_pago, "efectivo": m.efectivo,
            "nombre": m.nombre, "cantidad": m.cantidad, "precio_lista": m.precio_lista,
            "anulado": bool(m.anulado), "anulado_motivo": m.anulado_motivo}

# ---------- empleados ----------
# La lista la lee cualquiera: el desplegable de "peluquero" está en facturar y en
# la agenda, que usa el empleado todos los días. Tocarla es solo de la dueña.
def _empleado_o_404(db, emp_id: int):
    e = db.get(models.Empleado, emp_id)
    if not e: raise HTTPException(404, "Empleado no existe")
    return e

def token_sueldo(x_sueldo: str = Header(default="")):
    """El código con el que una empleada abrió su sueldo. None si no mandó ninguno."""
    return auth.verificar_token_sueldo(x_sueldo.strip())

def permitir_sueldo(db, user, quien, empleado_id: int):
    """Frena de verdad, acá y no en la pantalla.

    El login de la app es uno solo y compartido: sin esto, cualquiera que entre
    como empleado puede pedir el sueldo de cualquier otra cambiando un número en
    la dirección. La dueña sí ve a todas: es la que paga.
    """
    if es_dueno(user): return
    if quien is None:
        raise HTTPException(403, "Entrá con tu código")
    if quien != empleado_id:
        raise HTTPException(403, "Ese sueldo no es tuyo")

@app.post("/api/sueldos/entrar")
def entrar_a_sueldos(datos: EntrarSueldoIn, request: Request, db: Session = Depends(get_db),
                     _ = Depends(usuario_actual)):
    """Abre la pantalla de sueldos de una empleada con su código.

    Se pide cada vez: hay una sola tablet y un solo login, así que sin esto el
    sueldo de una queda a la vista de la otra. El permiso vive en memoria
    mientras la pantalla está abierta, y se frena por intentos como el login.
    """
    ip = request.client.host if request.client else "?"
    claves = [f"ip:{ip}", f"pin:{datos.empleado_id}"]
    faltan = _frenado(claves)
    if faltan:
        raise HTTPException(429, f"Demasiados intentos. Probá de nuevo en {faltan//60+1} min.")

    emp = db.get(models.Empleado, datos.empleado_id)
    pin = datos.pin.strip()
    # Mismo mensaje para "no existe", "no tiene código" y "el código está mal":
    # los tres son "no entrás", y distinguirlos le dice al que prueba por dónde
    # seguir probando.
    if not emp or not emp.activo or not emp.cobra_sueldo or not codigo_correcto(emp, pin):
        ahora = time.monotonic()
        for c in claves: _fallos.setdefault(c, []).append(ahora)
        # 403 y no 401 a propósito: la sesión de la app está perfecta, lo que no
        # abre es el código. Con 401 el frontend entiende "se venció la sesión",
        # te saca a la pantalla de login y errarle al código una vez te deja
        # afuera de la app entera.
        raise HTTPException(403, "Código incorrecto")
    for c in claves: _fallos.pop(c, None)
    # Los códigos de antes estaban solo con hash: entrando, queda a la vista de la dueña.
    if not emp.codigo:
        emp.codigo = pin
        db.commit()
    return {"token": auth.crear_token_sueldo(emp.id), "empleado": {"id": emp.id, "nombre": emp.nombre}}

def codigo_correcto(emp, pin: str) -> bool:
    if emp.codigo:
        return hmac.compare_digest(emp.codigo, pin)
    return bool(emp.pin_hash and emp.pin_salt) and hmac.compare_digest(
        emp.pin_hash, auth.hash_password(pin, emp.pin_salt))

def validar_codigo(pin: str) -> str:
    pin = (pin or "").strip()
    if not pin.isdigit() or not 4 <= len(pin) <= 8:
        raise HTTPException(400, "El código son de 4 a 8 números")
    return pin

@app.post("/api/sueldos/elegir-codigo")
def elegir_codigo(datos: EntrarSueldoIn, request: Request, db: Session = Depends(get_db),
                  _ = Depends(usuario_actual)):
    """La empleada que todavía no tiene código elige el suyo, y con eso entra.

    Solo mientras no tenga ninguno: la dueña no maneja códigos, y si una se lo
    olvida la dueña lo ve en Valores y comisiones.
    """
    ip = request.client.host if request.client else "?"
    faltan = _frenado([f"ip:{ip}"])
    if faltan:
        raise HTTPException(429, f"Demasiados intentos. Probá de nuevo en {faltan//60+1} min.")
    emp = db.get(models.Empleado, datos.empleado_id)
    if not emp or not emp.activo or not emp.cobra_sueldo:
        raise HTTPException(404, "Esa empleada no cobra sueldo")
    if emp.codigo or emp.pin_hash:
        raise HTTPException(409, "Ya tiene código: entrá con ese")
    emp.codigo = validar_codigo(datos.pin)
    db.commit()
    return {"token": auth.crear_token_sueldo(emp.id), "empleado": {"id": emp.id, "nombre": emp.nombre}}

@app.put("/api/empleados/{emp_id}/pin")
def poner_pin(emp_id: int, datos: PinIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Pone o saca el código de una empleada. Solo la dueña.

    Queda a la vista de la dueña, que es la que lo busca cuando alguien se lo
    olvida. Sin código, lo elige la empleada la próxima vez que entra.
    """
    e = _empleado_o_404(db, emp_id)
    pin = (datos.pin or "").strip()
    e.pin_salt = e.pin_hash = None
    e.codigo = validar_codigo(pin) if pin else None
    db.commit(); return {"ok": True, "tiene_pin": bool(e.codigo)}

@app.get("/api/sueldos/pendiente")
def sueldo_pendiente(empleado_id: int, hasta: str | None = None, user = Depends(usuario_actual),
                     quien = Depends(token_sueldo), db: Session = Depends(get_db)):
    permitir_sueldo(db, user, quien, empleado_id)
    try:
        tope = date.fromisoformat(hasta) if hasta else None
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    return resumen_pendiente(db, _empleado_o_404(db, empleado_id), tope)

def _sesion_para_tocar(db, sesion_id: int | None = None):
    """La sesión sobre la que se está trabajando, o un error.

    Sin id, la que está abierta. Una cerrada no se toca: mover un gasto después
    de pagado le cambia la cuenta a un reparto ya liquidado. No pide código, que
    se trabaja entre dos con una sola tablet.
    """
    ses = db.get(models.SesionDepilacion, sesion_id) if sesion_id else sesion_actual(db)
    if not ses: raise HTTPException(404, "No hay ninguna sesión abierta")
    if ses.cerrada: raise HTTPException(409, "Esa sesión ya se cerró")
    return ses

@app.post("/api/depilacion/gasto")
def gasto_depilacion(g: GastoDepiIn, user = Depends(usuario_actual),
                     db: Session = Depends(get_db)):
    """Un gasto de la sesión de depilación, cargado desde su pantalla.

    Lo carga la que lleva la sesión y nunca es privado: son los costos de SU
    reparto. El egreso conserva su propia fecha, que es cuándo salió la plata
    del cajón; de qué reparto se resta lo dice la sesión y no esa fecha.
    """
    if g.monto <= 0: raise HTTPException(400, "El monto tiene que ser mayor que cero")
    fecha = fecha_del_servicio(g.fecha, fecha_hora_now_utc().replace(tzinfo=None), "un gasto")
    # Mover plata de una caja a otra es de la dueña, igual que en Caja.
    if not es_dueno(user) and hora_argentina(fecha).date() != hoy_argentina():
        raise HTTPException(403, "Solo la dueña puede anotar un gasto de otro día")
    ses = _sesion_para_tocar(db, g.sesion_id) if g.sesion_id else sesion_para_cobrar(db)
    quien = ses.empleado.nombre if ses.empleado else "la que lleva la sesión"

    notas = None; de_quien = None
    # Queda escrito cuando un renglón fijo se pagó distinto. El número de una
    # sesión suelta no se discute de memoria tres semanas después, y el que lo
    # cambió es el que la está cerrando.
    fijo = pago_ayudante(db) if g.ayudante else 0
    if fijo and g.monto != fijo:
        pesos = lambda n: "$" + f"{n:,}".replace(",", ".")
        notas = f"Fijo {pesos(fijo)} · se pagó {pesos(g.monto)} · lo cambió {quien}"
    if g.ayudante and g.ayudante_id:
        de_quien = _empleado_o_404(db, g.ayudante_id).id
    por_defecto = ("Ayudante depilación" if g.ayudante
                   else "Máquina depilación" if g.maquina else "Insumos")
    eg = models.Egreso(
        numero=siguiente_numero_egreso(db),
        tipo=(g.tipo or "").strip() or por_defecto,
        concepto=(g.concepto or "").strip() or None,
        monto=g.monto, forma_pago=forma_de_pago(db, g.forma_pago or "Efectivo"), notas=notas, privado=False,
        fecha=fecha, depilacion=True, sesion_id=ses.id,
        ayudante=bool(g.ayudante), maquina=bool(g.maquina), empleado_id=de_quien)
    db.add(eg); db.commit(); db.refresh(eg)
    return {"id": eg.id, "numero": eg.numero, "sesion_id": ses.id}

class MontoGastoIn(BaseModel):
    monto: int
    forma_pago: str | None = None         # None = no la toques

def _gasto_de_sesion_abierta(db, egreso_id: int):
    """El gasto que se puede tocar: de depilación, no privado y de una sesión abierta."""
    e = db.get(models.Egreso, egreso_id)
    # 404 y no 403 si no es de depilación: un "no podés" ya le confirmaría que
    # existe. Desde acá se tocan los gastos de la depilación y nada más; los del
    # local se tocan en Caja, que es de la dueña.
    if not e or e.privado or not e.depilacion: raise HTTPException(404, "Gasto no existe")
    _sesion_para_tocar(db, e.sesion_id)
    return e

@app.put("/api/depilacion/gasto/{egreso_id}")
def corregir_gasto_depilacion(egreso_id: int, datos: MontoGastoIn,
                              _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Corrige el monto y la forma de pago de un gasto, sin cambiarle el número ni la hora.

    Pasa por las reglas de la SESIÓN —que no esté cerrada— y no por las de Caja,
    donde el empleado solo toca lo de hoy: una sesión se cierra días después.
    """
    if datos.monto <= 0: raise HTTPException(400, "El monto tiene que ser mayor que cero")
    e = _gasto_de_sesion_abierta(db, egreso_id)
    e.monto = datos.monto
    if datos.forma_pago is not None: e.forma_pago = forma_de_pago(db, datos.forma_pago)
    db.commit(); return {"ok": True, "monto": e.monto, "forma_pago": e.forma_pago}

@app.delete("/api/depilacion/gasto/{egreso_id}")
def borrar_gasto_depilacion(egreso_id: int, _ = Depends(usuario_actual),
                            db: Session = Depends(get_db)):
    """Saca un gasto de la sesión. Un egreso se anula; una liquidación no, y esa
    es justo la razón por la que el pago a la ayudante es un gasto y no un
    cierre: equivocarse en el monto se arregla borrando y volviendo a cargar."""
    e = _gasto_de_sesion_abierta(db, egreso_id)
    db.delete(e); db.commit(); return {"ok": True}

def anotar_correccion(db, ses, detalle: str, parte_antes: int, usuario: str | None = None):
    """Deja anotado un cambio en una sesión que ya se había cerrado. No hace commit.

    Solo se anota si la sesión tuvo un cierre: lo que pasa en una jornada abierta
    es trabajo, no una corrección.
    """
    if not cierres_de_sesion(db, ses.id): return
    db.add(models.CorreccionSesion(
        sesion_id=ses.id, usuario=usuario, detalle=detalle,
        parte_antes=parte_antes,
        parte_despues=cuenta_depilacion(db, ses)["parte_empleada"]))

def correcciones_de_sesion(db, sesion_id: int):
    return (db.query(models.CorreccionSesion)
              .filter(models.CorreccionSesion.sesion_id == sesion_id)
              .order_by(models.CorreccionSesion.id).all())

def cierres_de_sesion(db, sesion_id: int):
    """Lo que ya se pagó de esa sesión. Puede haber más de un cierre.

    La cuenta se sigue recalculando después de cerrar: si se factura algo más de
    esa sesión, el reparto sube. Con un solo cierre posible, esa diferencia no se
    podía cobrar por ninguna pantalla.
    """
    return db.query(models.Liquidacion).filter(
        models.Liquidacion.sesion_id == sesion_id).order_by(models.Liquidacion.id).all()

class AbrirSesionIn(BaseModel):
    empleado_id: int | None = None

@app.post("/api/depilacion/abrir")
def abrir_sesion_depilacion(datos: AbrirSesionIn, _ = Depends(usuario_actual),
                            db: Session = Depends(get_db)):
    """Abre una sesión de depilación eligiendo quién la lleva.

    Rebota si ya hay una abierta: dos abiertas a la vez es la forma de que lo que
    se factura caiga en la que no era y el reparto le llegue a la otra.
    """
    ya = sesion_actual(db)
    if ya:
        raise HTTPException(409, f"Ya hay una sesión abierta (la {ya.numero}). "
                                 "Cerrala antes de abrir otra.")
    if datos.empleado_id: _empleado_o_404(db, datos.empleado_id)
    ses = abrir_sesion(db, datos.empleado_id)
    db.commit()
    return {"id": ses.id, "numero": ses.numero}

class CambiarSesionIn(BaseModel):
    empleado_id: int

@app.put("/api/depilacion/sesion/{sesion_id}")
def cambiar_quien_lleva(sesion_id: int, datos: CambiarSesionIn, _ = Depends(usuario_actual),
                        db: Session = Depends(get_db)):
    """Corrige quién lleva la sesión. De esto cuelga de quién es la mitad, y la
    sesión se abre sola con la de Admin cuando nadie la abrió a mano."""
    ses = _sesion_para_tocar(db, sesion_id)
    ses.empleado_id = _empleado_o_404(db, datos.empleado_id).id
    db.commit(); return {"ok": True}

def _sesion_payload(db, ses) -> dict:
    """Todo lo de una sesión: lo facturado, lo cobrado, los gastos y el reparto.

    Es el cierre de caja de la depilación, que se mira aparte por ser otro
    negocio. No reemplaza a Caja: la plata sí está en el cajón del local.
    """
    comps = (db.query(models.Comprobante)
               .filter(models.Comprobante.sesion_id == ses.id,
                       models.Comprobante.activo == True)
               .order_by(models.Comprobante.fecha, models.Comprobante.numero).all())
    por_comp = pagos_por_comprobante(db, comps)
    # Dos renglones y no tres: la seña no es una forma de pago, cuenta en la
    # columna con la que se cobró. Las dos columnas suman lo que entra al reparto:
    # la seña por lo que dice el ticket, y en una sesión contada en efectivo, por lo que tapó.
    con_senas = not ses.reparto_efectivo
    senas = {s.id: s for s in db.query(models.Sena).filter(models.Sena.comprobante_id.in_(
        [c.id for c in comps]))} if comps else {}
    valor_sena = valor_de_senas(por_comp) if con_senas else {}
    cobrado = {}
    for c in comps:
        for pg in por_comp.get(c.id, []):
            forma = pg.forma_pago or "—"
            tapa = pg.saldado if pg.saldado is not None else pg.monto
            if pg.sena_id:
                sena = senas.get(pg.sena_id)
                forma = (sena.forma_pago if sena and sena.forma_pago else "Efectivo")
                tapa = valor_sena.get(pg.id, tapa)
            cobrado[forma] = cobrado.get(forma, 0) + tapa
    detalle = []
    for c in comps:
        est = estado_comprobante(db, c, por_comp)
        dif = diferencia_de_senas({c.id: por_comp.get(c.id, [])}) if con_senas else 0
        detalle.append({"id": c.id, "numero": c.numero,
                        "cliente": c.cliente_nombre, "cliente_id": c.cliente_id,
                        "dia": hora_argentina(c.fecha).date().isoformat(),
                        "hora": hora_argentina(c.fecha).strftime("%H:%M"),
                        "peluquero": c.peluquero,
                        "lineas": [{"nombre": l.nombre, "cantidad": l.cantidad} for l in c.lineas],
                        "total": est["total_final"] + dif, "saldo": est["saldo"],
                        "forma": forma_comprobante(db, c, por_comp)})
    q = cuenta_depilacion(db, ses)
    cierres = cierres_de_sesion(db, ses.id)
    pagado = sum(l.total or 0 for l in cierres)
    # Las que quedaron abiertas de antes. Avisan y no se esconden: es plata que
    # se debe, y la migración dejó así cada jornada vieja sin pagar.
    otras = [{"id": o.id, "numero": o.numero,
              "abierta": hora_argentina(o.abierta).date().isoformat() if o.abierta else None,
              "a_cargo": o.empleado.nombre if o.empleado else None}
             for o in db.query(models.SesionDepilacion).filter(
                 models.SesionDepilacion.cerrada.is_(None),
                 models.SesionDepilacion.id != ses.id)
               .order_by(models.SesionDepilacion.abierta).all()]
    return {
        "id": ses.id, "numero": ses.numero,
        "abierta": hora_argentina(ses.abierta).date().isoformat() if ses.abierta else None,
        "cerrada": hora_argentina(ses.cerrada).date().isoformat() if ses.cerrada else None,
        "a_cargo": ses.empleado.nombre if ses.empleado else None,
        "empleado_id": ses.empleado_id,
        "dias": dias_de_sesion(db, ses.id),
        "cuenta": q,
        "cobrado": cobrado,
        "comprobantes": detalle,
        # Lo ya pagado y lo que falta. Son dos números y no uno porque pueden no
        # coincidir: la cuenta sigue viva y lo facturado después de cerrar se
        # paga como una diferencia.
        "cerrado": ({"total": pagado, "veces": len(cierres)} if cierres else None),
        "pendiente": max(q["parte_empleada"] - pagado, 0),
        # Lo que se le pagó de más. No se muestra como una alarma: lo explica el
        # historial de correcciones, y al cerrarla vuelve al cajón como ajuste.
        "de_mas": max(pagado - q["parte_empleada"], 0),
        "correcciones": [{"fecha": hora_argentina(c.fecha).strftime("%d/%m %H:%M") if c.fecha else "",
                          "usuario": c.usuario, "detalle": c.detalle,
                          "antes": c.parte_antes, "despues": c.parte_despues}
                         for c in correcciones_de_sesion(db, ses.id)],
        "otras_abiertas": otras,
    }

@app.get("/api/depilacion/sesion")
def depilacion_sesion(id: int | None = None, _ = Depends(usuario_actual),
                      db: Session = Depends(get_db)):
    """La sesión abierta, o la que se pida por id. Sin ninguna abierta, no hay nada
    que mostrar y la pantalla ofrece abrirla."""
    ses = db.get(models.SesionDepilacion, id) if id else sesion_actual(db)
    if id and not ses: raise HTTPException(404, "Esa sesión no existe")
    if not ses: return {"sesion": None}
    return _sesion_payload(db, ses)

class ReabrirDepiIn(BaseModel):
    sesion_id: int

@app.post("/api/depilacion/reabrir")
def reabrir_depilacion(datos: ReabrirDepiIn, user = Depends(solo_dueno),
                       db: Session = Depends(get_db)):
    """Vuelve a abrir una sesión cerrada, para corregirla.

    Cerrada no acepta nada —ni trabajo, ni gasto, ni anular un ticket—, que es
    lo que protege un reparto ya pagado, pero deja sin salida el error que se
    descubre después. Los cierres no se tocan: lo pagado, pagado está.
    """
    ses = db.get(models.SesionDepilacion, datos.sesion_id)
    if not ses: raise HTTPException(404, "Esa sesión no existe")
    if not ses.cerrada: raise HTTPException(409, "Esa sesión ya está abierta")
    # Una sola abierta por vez: con dos, un cobro cae en cualquiera de las dos.
    otra = sesion_actual(db)
    if otra:
        raise HTTPException(409, f"Hay otra sesión abierta (la {otra.numero}). "
                                 "Cerrala antes de reabrir esta.")
    ses.cerrada = None
    anotar_correccion(db, ses, "Se reabrió",
                      cuenta_depilacion(db, ses)["parte_empleada"], user.get("usuario"))
    db.commit()
    return _sesion_payload(db, ses)

@app.get("/api/depilacion/sesiones")
def depilacion_sesiones(limite: int = 12, _ = Depends(usuario_actual),
                        db: Session = Depends(get_db)):
    """Las últimas sesiones, con lo que dejó cada una y si ya se cerró."""
    salida = []
    for ses in (db.query(models.SesionDepilacion)
                  .order_by(models.SesionDepilacion.abierta.desc(),
                            models.SesionDepilacion.id.desc())
                  .limit(max(1, min(limite, 60))).all()):
        q = cuenta_depilacion(db, ses)
        pagado = sum(l.total or 0 for l in cierres_de_sesion(db, ses.id))
        dias = dias_de_sesion(db, ses.id)
        salida.append({"id": ses.id, "numero": ses.numero,
                       "desde": dias[0] if dias else (
                           hora_argentina(ses.abierta).date().isoformat() if ses.abierta else None),
                       "hasta": dias[-1] if dias else None,
                       "dias": len(dias),
                       "a_cargo": ses.empleado.nombre if ses.empleado else None,
                       "base": q["base"], "gastos": q["gastos"],
                       "parte_empleada": q["parte_empleada"], "pagado": pagado,
                       "abierta": ses.cerrada is None,
                       "cerrada": pagado > 0 and pagado >= q["parte_empleada"],
                       "de_mas": max(pagado - q["parte_empleada"], 0),
                       "correcciones": len(correcciones_de_sesion(db, ses.id))})
    return salida

class CerrarDepiIn(BaseModel):
    sesion_id: int | None = None          # la abierta si no viene
    forma_pago: str = "Efectivo"
    notas: str | None = None
    fecha_pago: str | None = None         # a qué caja va el egreso; por defecto hoy

@app.post("/api/depilacion/cerrar")
def cerrar_depilacion(datos: CerrarDepiIn, user = Depends(usuario_actual),
                      db: Session = Depends(get_db)):
    """Paga la sesión: guarda la foto del reparto, anota el egreso y la cierra.

    Sin nada para pagar la cierra igual: cerrada es que no recibe más trabajo,
    no que esté saldada. Cada sesión se salda en su propio cierre, y si le tocaba
    menos de lo que cobró la diferencia vuelve al cajón como un ajuste de HOY.
    """
    ses = db.get(models.SesionDepilacion, datos.sesion_id) if datos.sesion_id else sesion_actual(db)
    if not ses: raise HTTPException(404, "No hay ninguna sesión para cerrar")
    if not ses.empleado_id: raise HTTPException(400, "Esa sesión no tiene a nadie a cargo")
    emp = _empleado_o_404(db, ses.empleado_id)
    q = cuenta_depilacion(db, ses)
    # Lo que falta pagar, que no siempre es el reparto entero: puede haberse
    # cerrado antes y haberse facturado algo después.
    cierres = cierres_de_sesion(db, ses.id)
    pagado = sum(l.total or 0 for l in cierres)
    pendiente = q["parte_empleada"] - pagado
    if pendiente == 0:
        if ses.cerrada: raise HTTPException(409, "Esa sesión ya está cerrada")
        ses.cerrada = fecha_hora_now_utc().replace(tzinfo=None)
        db.commit()
        return {"id": ses.id, "total": 0, "egreso_numero": None, "diferencia": False,
                "sin_pagar": True}

    dias = dias_de_sesion(db, ses.id)
    liq = models.Liquidacion(
        empleado_id=emp.id,
        # Informativos, como en el sueldo: de cuándo a cuándo fue la sesión. Lo
        # que entra lo decide `sesion_id`, no estas fechas.
        desde=dias[0] if dias else None, hasta=dias[-1] if dias else None,
        valor_hora=vh_de(emp), comision_pct=None,
        minutos_total=0, minutos_comision=0, minutos_pagados=0,
        total_comisiones=0, total_horas=0,
        total=pendiente, notas=datos.notas, parcial=False,
        depilacion=True, sesion_id=ses.id, recaudado=q["base"], gastos=q["gastos"])
    db.add(liq); db.flush()

    # El monto va FIRMADO —en negativo es plata que vuelve al cajón— y no en una
    # tabla aparte, que el arqueo, los reportes, el Excel y los gráficos ya suman
    # egresos. Privado solo si lo cerró la dueña.
    rango = (f"{dias[0]} a {dias[-1]}" if len(dias) > 1 else (dias[0] if dias else "sin días"))
    # Lo que no es el primer pago de la sesión es un ajuste, y se llama así en la
    # caja: el egreso del cierre viejo no se toca —esa plata salió de verdad— y
    # este dice qué la movió.
    ajuste = bool(cierres)
    eg = models.Egreso(
        numero=siguiente_numero_egreso(db), tipo=tipo_de_sueldo(db).nombre,
        concepto=(f"Ajuste sesión #{ses.numero}" if ajuste
                  else f"Depilación {emp.nombre} ({rango})"),
        # Sin forma de pago el egreso no entra en el arqueo de efectivo y la caja
        # pide más plata de la que hay, sin nada que lo explique. La pantalla
        # siempre la manda; esto es para el que cierre por la API.
        monto=pendiente, forma_pago=forma_de_pago(db, datos.forma_pago or "Efectivo"), notas=datos.notas,
        privado=es_dueno(user),
        fecha=fecha_del_servicio(datos.fecha_pago,
                                 fecha_hora_now_utc().replace(tzinfo=None), "un pago"))
    db.add(eg); db.flush()
    liq.egreso_id = eg.id
    # La sesión queda cerrada. Si después se factura algo suyo, el reparto sube y
    # esa diferencia se cobra con otro cierre de la misma sesión: cerrada no
    # quiere decir que la cuenta murió, quiere decir que no es la de hoy.
    ses.cerrada = fecha_hora_now_utc().replace(tzinfo=None)
    db.commit()
    return {"id": liq.id, "total": pendiente, "le_tocaba": liq.total,
            "egreso_numero": eg.numero, "ajuste": ajuste,
            "diferencia": bool(pagado)}

@app.put("/api/sueldos/horas")
def cargar_horas(h: HorasIn, user = Depends(usuario_actual),
                 quien = Depends(token_sueldo), db: Session = Depends(get_db)):
    """Las horas de un día. Se pisa el valor del día en vez de sumar: la empleada
    corrige lo que puso, no acumula intentos."""
    permitir_sueldo(db, user, quien, h.empleado_id)
    _empleado_o_404(db, h.empleado_id)
    tandas = validar_tandas(h.tandas or [])
    minutos = sum(_a_min(b) - _a_min(a) for a, b in tandas) if tandas else (h.minutos or 0)
    if minutos < 0: raise HTTPException(400, "Las horas no pueden ser negativas")
    if minutos > 24 * 60: raise HTTPException(400, "No entran más de 24 horas en un día")
    fila = (db.query(models.HoraTrabajada)
              .filter(models.HoraTrabajada.empleado_id == h.empleado_id,
                      models.HoraTrabajada.fecha == h.fecha,
                      models.HoraTrabajada.liquidacion_id.is_(None)).first())
    # Un día que ya se pagó no se vuelve a declarar: reaparece pendiente por una
    # comisión nueva, con el casillero de horas vacío, y cargarlas ahí es pagar
    # dos veces las mismas horas.
    if not fila:
        pagado = (db.query(models.HoraTrabajada)
                    .filter(models.HoraTrabajada.empleado_id == h.empleado_id,
                            models.HoraTrabajada.fecha == h.fecha,
                            models.HoraTrabajada.liquidacion_id.isnot(None))
                    .join(models.Liquidacion,
                          models.HoraTrabajada.liquidacion_id == models.Liquidacion.id)
                    .with_entities(models.Liquidacion.hasta).first())
        if pagado:
            raise HTTPException(400,
                f"Las horas de ese día ya se pagaron en el cierre del {pagado[0]}. "
                "La comisión de un trabajo nuevo sí se paga; las horas no se cargan de nuevo.")
    # Un día que todavía no pasó no se declara, y es el único límite: las horas
    # de cualquier día vivido las carga ella, tenga o no un ticket detrás. El
    # día sin ningún trabajo sale marcado en la pantalla de la dueña.
    try:
        cuando = date.fromisoformat(h.fecha)
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    if cuando > hoy_argentina():
        raise HTTPException(400, "Ese día todavía no pasó")
    if h.falta:
        if tuvo_trabajos(db, _empleado_o_404(db, h.empleado_id), cuando):
            raise HTTPException(400, "Ese día tiene trabajos a su nombre")
        tandas, minutos = [], 0
    elif minutos == 0:
        if fila: db.delete(fila)
        db.commit(); return {"ok": True, "minutos": 0}
    if not fila:
        fila = models.HoraTrabajada(empleado_id=h.empleado_id, fecha=h.fecha)
        db.add(fila)
    fila.minutos = minutos
    fila.falta = h.falta
    ((fila.desde, fila.hasta), (fila.desde2, fila.hasta2), (fila.desde3, fila.hasta3),
     (fila.desde4, fila.hasta4)) = (tandas + [(None, None)] * TANDAS_MAX)[:TANDAS_MAX]
    db.commit(); return {"ok": True, "minutos": minutos}

def tuvo_trabajos(db, emp, dia: date) -> bool:
    """Si ese día tiene algún trabajo a comisión a su nombre, pagado o no: si facturó, vino."""
    iso = dia.isoformat()
    if db.query(models.TrabajoComision).filter(models.TrabajoComision.empleado_id == emp.id,
                                               models.TrabajoComision.fecha == iso).first():
        return True
    return any(d["fecha"] == iso and d["trabajos"] for d in resumen_pendiente(db, emp, dia)["dias"])

def _a_min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)

TANDAS_MAX = 4

def validar_tandas(tandas) -> list[tuple[str, str]]:
    """De una a cuatro tandas del mismo día, en orden y sin pisarse."""
    if len(tandas) > TANDAS_MAX: raise HTTPException(400, f"Van como mucho {TANDAS_MAX} tandas por día")
    salida = []
    for t in tandas:
        _valida_tramo(t.desde, t.hasta)
        if salida and t.desde < salida[-1][1]:
            raise HTTPException(400, "Una tanda empieza antes de que termine la anterior")
        salida.append((t.desde, t.hasta))
    return salida

def tandas_de(h) -> list[list[str]]:
    return [[a, b] for a, b in ((h.desde, h.hasta), (h.desde2, h.hasta2), (h.desde3, h.hasta3),
                                (h.desde4, h.hasta4)) if a and b]

@app.put("/api/sueldos/trabajo-minutos")
def cargar_minutos_trabajo(m: MinutosTrabajoIn, user = Depends(usuario_actual),
                           quien = Depends(token_sueldo), db: Session = Depends(get_db)):
    """Cuánto duró un trabajo a comisión.

    Si viene de un comprobante la línea ya existe y esto es lo único que la
    empleada agrega; si es suelto, corrige lo que puso al cargarlo.
    """
    permitir_sueldo(db, user, quien, m.empleado_id)
    _empleado_o_404(db, m.empleado_id)
    if m.minutos < 0 or m.minutos > 24 * 60:
        raise HTTPException(400, "Duración fuera de rango")
    if bool(m.linea_id) == bool(m.trabajo_id):
        raise HTTPException(400, "Falta decir de qué trabajo se habla")
    if m.trabajo_id:
        t = db.get(models.TrabajoComision, m.trabajo_id)
        if not t: raise HTTPException(404, "Ese trabajo no existe")
    else:
        t = db.query(models.TrabajoComision).filter_by(linea_id=m.linea_id).first()
    if t and t.liquidacion_id:
        raise HTTPException(400, "Ese trabajo ya está en una liquidación cerrada")
    if t: t.minutos = m.minutos
    else: db.add(models.TrabajoComision(linea_id=m.linea_id, empleado_id=m.empleado_id,
                                        minutos=m.minutos))
    db.commit(); return {"ok": True}

def sacar_de_caja(db, monto: int, forma: str, efectivo: int | None, **egreso):
    """Los egresos de una plata que sale del cajón: uno, o dos si es mixto.

    Mixto son dos egresos, uno por forma, y no uno que diga "Mixto": el arqueo
    suma por forma de pago, y uno solo dejaría el efectivo de la caja mal.
    """
    if (forma or "").strip().lower() == "mixto":
        if not efectivo or not 0 < efectivo < monto:
            raise HTTPException(400, "En un pago mixto, el efectivo va entre 1 peso y el total")
        partes = [(efectivo, "Efectivo"), (monto - efectivo, "Transferencia")]
    else:
        partes = [(monto, forma_de_pago(db, forma or "Efectivo"))]
    egresos = []
    for plata, f in partes:
        e = models.Egreso(numero=siguiente_numero_egreso(db), tipo=tipo_de_sueldo(db).nombre,
                          monto=plata, forma_pago=f, **egreso)
        db.add(e); db.flush()
        egresos.append(e)
    return egresos + [None] * (2 - len(egresos))

def forma_de_egresos(e1, e2) -> str | None:
    if e1 and e2: return "Mixto"
    return e1.forma_pago if e1 else None

class PagoSueldoIn(BaseModel):
    empleado_id: int
    forma_pago: str = "Efectivo"         # "Efectivo", "Transferencia" o "Mixto"
    efectivo: int | None = None          # cuánto va en efectivo, si es mixto
    notas: str | None = None
    # Hasta otro día que las demás: a la que le falta el horario de hoy se le
    # paga hasta ayer, sin frenar a las otras.
    hasta: str | None = None
class PagarIn(BaseModel):
    hasta: str                           # lo trabajado hasta ese día, inclusive
    fecha: str | None = None             # el día de la caja en que sale la plata
    pagos: list[PagoSueldoIn]

@app.post("/api/sueldos/pagar")
def pagar_sueldos(datos: PagarIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Paga lo trabajado hasta un día a una o varias empleadas, todo junto.

    En un solo pedido: o se pagan todas o ninguna. Cada una queda con su
    liquidación —la foto— y su egreso, y lo que pasó después de `hasta` sigue
    pendiente para el próximo pago.
    """
    try:
        hasta = date.fromisoformat(datos.hasta)
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    if hasta > hoy_argentina(): raise HTTPException(400, "Ese día todavía no pasó")
    if not datos.pagos: raise HTTPException(400, "No hay a quién pagarle")
    if len({p.empleado_id for p in datos.pagos}) != len(datos.pagos):
        raise HTTPException(400, "Hay una empleada repetida")
    cuando = fecha_del_servicio(datos.fecha, fecha_hora_now_utc().replace(tzinfo=None), "un sueldo")
    # Trabadas hasta el commit: dos pagos al mismo tiempo leerían el mismo
    # pendiente y lo pagarían dos veces.
    (db.query(models.Empleado).filter(models.Empleado.id.in_([p.empleado_id for p in datos.pagos]))
       .with_for_update().all())
    hechos = []
    for p in datos.pagos:
        emp = _empleado_o_404(db, p.empleado_id)
        try:
            suyo = date.fromisoformat(p.hasta) if p.hasta else hasta
        except ValueError:
            raise HTTPException(400, "Fecha inválida")
        if suyo > hoy_argentina(): raise HTTPException(400, "Ese día todavía no pasó")
        r = resumen_pendiente(db, emp, suyo)
        frenar_pago(emp, r)
        liq = models.Liquidacion(
            empleado_id=emp.id, desde=r["desde"] or r["inicio"], hasta=r["hasta"],
            valor_hora=r["valor_hora"], comision_pct=None,
            minutos_total=r["minutos_total"], minutos_comision=r["minutos_comision"],
            minutos_pagados=r["minutos_pagados"],
            total_comisiones=r["total_comisiones"], total_horas=r["total_horas"],
            total_fijo=r["total_fijo"] or None,
            descuentos=r["descuentos"], total=r["total"], notas=p.notas, parcial=False)
        db.add(liq); db.flush()
        sacar_foto(db, emp, r, liq)
        e1, e2 = sacar_de_caja(
            db, liq.total, p.forma_pago, p.efectivo,
            concepto=f"Sueldo {emp.nombre} ({_dm(r['desde'] or r['inicio'])} a {_dm(r['hasta'])})",
            notas=p.notas, fecha=cuando,
            # Privado siempre y no según la marca del tipo: lo que se le paga a
            # la empleada no es asunto de la empleada.
            privado=True)
        liq.egreso_id = e1.id
        liq.egreso2_id = e2.id if e2 else None
        hechos.append({"empleado": emp.nombre, "id": liq.id, "total": liq.total,
                       "egresos": [e.numero for e in (e1, e2) if e]})
    db.commit()
    return {"pagos": hechos, "total": sum(h["total"] for h in hechos)}

def _dm(iso: str | None) -> str:
    if not iso: return "—"
    a, m, d = iso.split("-")
    return f"{int(d)}/{int(m)}"

def frenar_pago(emp, r):
    """Lo que no deja pagar, dicho con el nombre de quién es."""
    if r["sin_tiempo"]:
        raise HTTPException(400, f"{emp.nombre}: {r['sin_tiempo']} trabajo(s) sin duración. "
                                 "Sin eso no se sabe cuántas horas pagar aparte.")
    if r["dias_sin_horas"]:
        raise HTTPException(400, f"{emp.nombre}: falta el horario del " + ", ".join(
            _dm(f) for f in r["dias_sin_horas"]) + ". Sin horas, esos días se pagan solo por comisión.")
    if r["minutos_pagados"] and not r["valor_hora"] and not r["fijo_semanal"]:
        raise HTTPException(400, f"{emp.nombre} no tiene valor hora. Ponéselo en Valores y comisiones.")
    if r["vacio"] or not r["ganado"]:
        raise HTTPException(400, f"{emp.nombre} no tiene nada para cobrar hasta ese día")
    if r["total"] <= 0:
        raise HTTPException(400, f"{emp.nombre}: los adelantos y productos cubren todo lo trabajado. "
                                 "Quedan para el próximo pago.")

def sacar_foto(db, emp, r, liq):
    """Ata a la liquidación exactamente lo que se contó en el resumen."""
    for d in r["dias"]:
        if d["id"]:
            db.get(models.HoraTrabajada, d["id"]).liquidacion_id = liq.id
        for t in d["trabajos"]:
            # Los sueltos ya son una fila; los que vienen de una línea pueden no
            # tenerla todavía, si nadie les cargó los minutos.
            fila = db.get(models.TrabajoComision, t["id"]) if t["id"] else None
            if not fila and t["linea_id"]:
                fila = db.query(models.TrabajoComision).filter_by(linea_id=t["linea_id"]).first()
            if not fila:
                fila = models.TrabajoComision(linea_id=t["linea_id"], empleado_id=emp.id)
                db.add(fila)
            # La foto se completa SIEMPRE y no solo cuando la fila es nueva: una
            # que ya existía guarda el id de la línea y nada más.
            fila.liquidacion_id = liq.id
            fila.minutos = t["minutos"]
            fila.fecha = t["fecha"]; fila.nombre = t["nombre"]; fila.cantidad = t["cantidad"]
            fila.base = t["base"]; fila.comision = t["comision"]
    for m in r["movimientos"]:
        db.get(models.MovimientoSueldo, m["id"]).liquidacion_id = liq.id

# ---------- adelantos y productos ----------
# Lo que se descuenta del próximo pago. Lo pide la empleada desde su pantalla, o
# la dueña por ella.

class AdelantoIn(BaseModel):
    empleado_id: int; monto: int
    forma_pago: str = "Efectivo"; efectivo: int | None = None
    clave: str | None = Field(None, max_length=64)
class ProductoSueldoIn(BaseModel):
    empleado_id: int; item_id: int; cantidad: int = 1
    precio: int                          # lo que paga por cada uno
    clave: str | None = Field(None, max_length=64)

def _mov_repetido(db, clave, igual) -> dict | None:
    """Lo que se hizo con esa clave, si el pedido es el mismo; 409 si no."""
    if not clave: return None
    m = db.query(models.MovimientoSueldo).filter_by(clave=clave).first()
    if not m: return None
    if m.anulado or not igual(m):
        raise HTTPException(409, f"Ya se anotó otra cosa con este pedido: {m.tipo} de ${m.monto:,}".replace(",", "."))
    return mov_dict(m)

def _empleada_que_cobra(db, emp_id):
    emp = _empleado_o_404(db, emp_id)
    if not emp.cobra_sueldo: raise HTTPException(400, f"{emp.nombre} no cobra sueldo")
    return emp

@app.post("/api/sueldos/adelanto")
def dar_adelanto(a: AdelantoIn, user = Depends(usuario_actual), quien = Depends(token_sueldo),
                 db: Session = Depends(get_db)):
    permitir_sueldo(db, user, quien, a.empleado_id)
    emp = _empleada_que_cobra(db, a.empleado_id)
    if not 0 < a.monto <= 10_000_000: raise HTTPException(400, "Monto inválido")
    forma = "Mixto" if a.forma_pago.strip().lower() == "mixto" else forma_de_pago(db, a.forma_pago)
    if (ya := _mov_repetido(db, a.clave, lambda m: (m.empleado_id, m.tipo, m.monto, m.forma_pago)
                            == (emp.id, "adelanto", a.monto, forma))): return ya
    e1, e2 = sacar_de_caja(db, a.monto, forma, a.efectivo, concepto=f"Adelanto {emp.nombre}",
                           fecha=fecha_hora_now_utc().replace(tzinfo=None),
                           # Uno que da el empleado nunca es privado: le dejaría
                           # el arqueo pidiendo plata que no ve salir.
                           privado=es_dueno(user))
    m = models.MovimientoSueldo(
        empleado_id=emp.id, tipo="adelanto", fecha=hoy_argentina().isoformat(), monto=a.monto,
        forma_pago=forma, efectivo=a.efectivo if forma == "Mixto" else None,
        egreso_id=e1.id, egreso2_id=e2.id if e2 else None,
        usuario=user.get("usuario"), clave=a.clave)
    db.add(m); db.commit()
    return mov_dict(m)

@app.post("/api/sueldos/producto")
def llevar_producto(p: ProductoSueldoIn, user = Depends(usuario_actual), quien = Depends(token_sueldo),
                    db: Session = Depends(get_db)):
    """Un producto del inventario que se descuenta del próximo pago.

    El precio lo pone quien se lo lleva, y queda al lado el de la lista para que
    la dueña lo vea antes de pagar. Sale del stock ahora, que es cuando se va.
    """
    permitir_sueldo(db, user, quien, p.empleado_id)
    emp = _empleada_que_cobra(db, p.empleado_id)
    item = db.get(models.Item, p.item_id)
    if not item or not item.activo or not item.es_producto: raise HTTPException(404, "Ese producto no existe")
    if not 1 <= p.cantidad <= 100: raise HTTPException(400, "Cantidad inválida")
    if not 0 <= p.precio <= 10_000_000: raise HTTPException(400, "Precio inválido")
    if (ya := _mov_repetido(db, p.clave, lambda m: (m.empleado_id, m.tipo, m.item_id, m.cantidad, m.monto)
                            == (emp.id, "producto", item.id, p.cantidad, p.precio * p.cantidad))): return ya
    if item.stock_actual is not None:
        if p.cantidad > item.stock_actual:
            raise HTTPException(400, f"De {item.nombre} quedan {max(item.stock_actual, 0)}")
        log_stock(db, item, "venta", -p.cantidad, f"{emp.nombre}, se descuenta del sueldo",
                  user.get("usuario", "?"))
        item.stock_actual -= p.cantidad
    m = models.MovimientoSueldo(
        empleado_id=emp.id, tipo="producto", fecha=hoy_argentina().isoformat(),
        monto=p.precio * p.cantidad, item_id=item.id, nombre=item.nombre, cantidad=p.cantidad,
        precio_lista=item.precio, usuario=user.get("usuario"), clave=p.clave)
    db.add(m); db.commit()
    return mov_dict(m)

@app.delete("/api/sueldos/movimientos/{mov_id}")
def anular_movimiento(mov_id: int, motivo: str | None = None, user = Depends(usuario_actual),
                      quien = Depends(token_sueldo), db: Session = Depends(get_db)):
    """Anula un adelanto o un producto: la plata vuelve a la caja y el producto al stock.

    Se marca y no se borra, como un cobro. El egreso sí se borra, que es como se
    anula un egreso en Caja y lo que hace que el arqueo vuelva a cerrar.
    """
    m = db.get(models.MovimientoSueldo, mov_id)
    if not m: raise HTTPException(404, "No existe")
    permitir_sueldo(db, user, quien, m.empleado_id)
    texto = exigir_motivo(motivo)
    if m.anulado: raise HTTPException(409, "Ya estaba anulado")
    if m.liquidacion_id: raise HTTPException(409, "Ya se descontó en un pago: lo pagado no se toca")
    if not es_dueno(user) and m.fecha != hoy_argentina().isoformat():
        raise HTTPException(403, "Solo la dueña puede anular algo de otro día")
    egresos = [db.get(models.Egreso, i) for i in (m.egreso_id, m.egreso2_id) if i]
    m.egreso_id = m.egreso2_id = None
    db.flush()
    for e in egresos:
        if e: db.delete(e)
    if m.tipo == "producto" and m.item_id:
        item = db.get(models.Item, m.item_id)
        if item and item.stock_actual is not None:
            log_stock(db, item, "anulacion", m.cantidad or 0, f"Anulado: {texto}", user.get("usuario", "?"))
            item.stock_actual += m.cantidad or 0
    m.anulado = True
    m.anulado_por = user.get("usuario")
    m.anulado_motivo = texto
    m.anulado_en = fecha_hora_now_utc().replace(tzinfo=None)
    db.commit()
    return {"ok": True}

@app.get("/api/sueldos/productos")
def productos_para_llevar(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """El inventario que se puede llevar: los productos activos, con lo que queda."""
    return [{"id": i.id, "nombre": i.nombre, "precio": i.precio, "precio_transfer": i.precio_transfer,
             "stock": i.stock_actual}
            for i in db.query(models.Item)
                       .filter(models.Item.activo == True, models.Item.es_producto == True)
                       .order_by(models.Item.nombre)]

# ---------- el registro: horas y trabajos por semana ----------

@app.get("/api/sueldos/registro")
def registro_sueldos(dias: int = 30, desde: str | None = None, hasta: str | None = None,
                     _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Horas en el local y trabajos con comisión de cada una, por semana de sábado a viernes.

    Cuenta solo los días entre `desde` y `hasta`, y nunca antes del arranque de los
    sueldos; las semanas de las puntas van recortadas. Lo pagado sale de la foto y
    lo pendiente del resumen en vivo: es el mismo trabajo.
    """
    hoy = hoy_argentina()
    arranque = arranque_sueldos(db)
    try:
        f_fin = min(date.fromisoformat(hasta), hoy) if hasta else hoy
        f_ini = (date.fromisoformat(desde) if desde
                 else f_fin - timedelta(days=(dias - 1) if dias > 0 and not hasta else 7 * 26))
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    if arranque: f_ini = max(f_ini, date.fromisoformat(arranque))
    f_ini = max(min(f_ini, f_fin), f_fin - timedelta(days=7 * 53 - 1))
    fin = ciclo_de(f_fin)[1]
    inicio = ciclo_de(f_ini)[0]
    semanas = (fin - inicio).days // 7 + 1
    lim = (f_ini.isoformat(), f_fin.isoformat())
    cual = lambda f: (date.fromisoformat(f) - inicio).days // 7
    salida = []
    for emp in db.query(models.Empleado).order_by(models.Empleado.nombre):
        sem = [{"minutos": 0, "faltas": 0, "trabajos": 0, "minutos_trabajos": 0, "comisiones": 0}
               for _ in range(semanas)]
        for h in db.query(models.HoraTrabajada).filter(
                models.HoraTrabajada.empleado_id == emp.id,
                models.HoraTrabajada.fecha.between(*lim)):
            sem[cual(h.fecha)]["minutos"] += h.minutos or 0
            sem[cual(h.fecha)]["faltas"] += 1 if h.falta else 0
        trabajos = [(t.fecha, t.minutos or 0, t.comision or 0) for t in db.query(models.TrabajoComision).filter(
            models.TrabajoComision.empleado_id == emp.id,
            models.TrabajoComision.liquidacion_id.isnot(None),
            models.TrabajoComision.fecha.between(*lim))]
        if emp.cobra_sueldo:
            trabajos += [(t["fecha"], t["minutos"], t["comision"])
                         for d in resumen_pendiente(db, emp)["dias"] if lim[0] <= d["fecha"] <= lim[1]
                         for t in d["trabajos"]]
        for f, mins, com in trabajos:
            s = sem[cual(f)]
            s["trabajos"] += 1; s["minutos_trabajos"] += mins; s["comisiones"] += com
        if emp.cobra_sueldo or any(s["minutos"] or s["trabajos"] or s["faltas"] for s in sem):
            salida.append({"id": emp.id, "nombre": emp.nombre, "semanas": sem})
    return {"semanas": [{"desde": max(inicio + timedelta(days=7 * i), f_ini).isoformat(),
                         "hasta": min(inicio + timedelta(days=7 * i + 6), f_fin).isoformat(),
                         "en_curso": inicio + timedelta(days=7 * i) <= hoy <= inicio + timedelta(days=7 * i + 6)}
                        for i in range(semanas)],
            "desde": f_ini.isoformat(), "hasta": f_fin.isoformat(), "arranque": arranque,
            "empleadas": salida}

class ArranqueIn(BaseModel):
    fecha: str | None = None              # None saca el corte: vuelve todo

@app.get("/api/sueldos/arranque")
def que_deja_afuera(fecha: str, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Qué dejaría de aparecer si el corte se pusiera en esa fecha.

    Contesta el backend y no la pantalla porque el corte vale para TODAS, y la
    pantalla tiene cargado el resumen de una sola: contando ahí, el cartel decía
    "dejan de aparecer 2 ciclos" cuando dejaban de aparecer los de todo el local.
    """
    try:
        date.fromisoformat(fecha)
    except ValueError:
        raise HTTPException(400, "Fecha inválida (se espera AAAA-MM-DD)")
    detalle, dias, total = [], 0, 0
    for emp in db.query(models.Empleado).order_by(models.Empleado.nombre).all():
        viejos = [d for d in resumen_pendiente(db, emp)["dias"]
                  if d["fecha"] < fecha and (d["minutos"] or d["trabajos"])]
        if not viejos: continue
        suyo = sum(d["total"] for d in viejos)
        detalle.append({"nombre": emp.nombre, "dias": len(viejos), "total": suyo})
        dias += len(viejos); total += suyo
    return {"dias": dias, "total": total, "empleadas": len(detalle), "detalle": detalle}

@app.put("/api/sueldos/arranque")
def set_arranque_sueldos(datos: ArranqueIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Mueve el borrón y cuenta nueva de los sueldos.

    No borra nada: lo anterior al corte deja de aparecer como pendiente y ya, así
    que correrlo para atrás lo devuelve.
    """
    valor = (datos.fecha or "").strip()[:10]
    if valor:
        try:
            date.fromisoformat(valor)
        except ValueError:
            raise HTTPException(400, "Fecha inválida (se espera AAAA-MM-DD)")
    fila = db.query(models.Config).filter_by(clave="sueldos_arranque").first()
    if fila: fila.valor = valor
    else: db.add(models.Config(clave="sueldos_arranque", valor=valor))
    db.commit()
    return {"ok": True, "arranque": arranque_sueldos(db)}

@app.post("/api/sueldos/trabajo-suelto")
def crear_trabajo_suelto(t: TrabajoSueltoIn, user = Depends(usuario_actual),
                         quien = Depends(token_sueldo), db: Session = Depends(get_db)):
    """Un trabajo a comisión que no quedó en ningún comprobante.

    Se atendió a alguien y no se facturó. Queda marcado para que la dueña vea
    cuál no tiene respaldo antes de pagar. El monto no se tipea: sale del precio
    del ítem, así nadie escribe el número que le conviene.
    """
    permitir_sueldo(db, user, quien, t.empleado_id)
    _empleado_o_404(db, t.empleado_id)
    item = db.get(models.Item, t.item_id)
    if not item: raise HTTPException(404, "Ese ítem no existe")
    if not item.es_comision: raise HTTPException(400, "Ese ítem no se paga por comisión")
    if t.cantidad < 1: raise HTTPException(400, "La cantidad tiene que ser al menos 1")
    # Sin tiempo no se sabe cuánto descontarle a las horas del día.
    if not t.minutos or t.minutos < 0:
        raise HTTPException(400, "Poné cuánto duró el trabajo")
    if t.minutos > 24 * 60: raise HTTPException(400, "Duración fuera de rango")
    try:
        date.fromisoformat(t.fecha)
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    nuevo = models.TrabajoComision(
        empleado_id=t.empleado_id, item_id=item.id, nombre=item.nombre,
        cantidad=t.cantidad, fecha=t.fecha, minutos=t.minutos)
    db.add(nuevo); db.commit(); db.refresh(nuevo)
    return {"id": nuevo.id}

@app.delete("/api/sueldos/trabajo-suelto/{trabajo_id}")
def borrar_trabajo_suelto(trabajo_id: int, user = Depends(usuario_actual),
                          quien = Depends(token_sueldo), db: Session = Depends(get_db)):
    t = db.get(models.TrabajoComision, trabajo_id)
    if not t: raise HTTPException(404, "No existe")
    permitir_sueldo(db, user, quien, t.empleado_id)
    if t.linea_id: raise HTTPException(400, "Ese trabajo viene de un comprobante: se saca anulando el comprobante")
    if t.liquidacion_id: raise HTTPException(400, "Ese trabajo ya está en una liquidación cerrada")
    db.delete(t); db.commit(); return {"ok": True}

@app.put("/api/comprobantes/{comp_id}/peluquero")
def poner_peluquero(comp_id: int, datos: PeluqueroIn, _ = Depends(usuario_actual),
                    db: Session = Depends(get_db)):
    """Completa quién atendió en un comprobante ya hecho.

    Es lo único editable de un comprobante cobrado, y a propósito: los importes no
    se tocan nunca después de emitido. Pero el peluquero se olvida seguido y sin
    él la comisión de ese trabajo no le llega a nadie.
    """
    comp = db.get(models.Comprobante, comp_id)
    if not comp or not comp.activo: raise HTTPException(404, "Comprobante no existe")
    nombre = nombre_propio(datos.peluquero.strip())
    if not nombre: raise HTTPException(400, "Falta el nombre")
    emp = db.query(models.Empleado).filter(models.Empleado.nombre == nombre).first()
    if not emp:
        raise HTTPException(400, f"'{nombre}' no está en la lista de empleados")
    comp.peluquero = emp.nombre
    db.commit(); return {"ok": True, "peluquero": emp.nombre}

@app.get("/api/sueldos/items-comision")
def items_a_comision(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """El catálogo que sirve para cargar un trabajo suelto."""
    return [{"id": i.id, "nombre": i.nombre, "categoria": i.categoria, "precio": i.precio,
             "comision_pct": i.comision_pct, "duracion_min": i.duracion_min}
            for i in db.query(models.Item)
                       .filter(models.Item.activo == True, models.Item.es_comision == True)
                       .order_by(models.Item.categoria, models.Item.nombre)]

@app.get("/api/sueldos/liquidaciones")
def listar_liquidaciones(empleado_id: int | None = None, limite: int = 20,
                         de: str = "pelu",
                         user = Depends(usuario_actual), quien = Depends(token_sueldo),
                         db: Session = Depends(get_db)):
    # La empleada ve los suyos y nada más, aunque pida otro id o no pida ninguno.
    if not es_dueno(user):
        if quien is None: raise HTTPException(403, "Entrá con tu código")
        empleado_id = quien
    q = db.query(models.Liquidacion)
    if empleado_id: q = q.filter(models.Liquidacion.empleado_id == empleado_id)
    # Los días de depilación pagados se miran en la pantalla de depilación, no en
    # Sueldos: son dos cosas distintas y se cierran por separado.
    if de == "depi": q = q.filter(models.Liquidacion.depilacion == True)
    elif de != "todo": q = q.filter(_no_depi(models.Liquidacion.depilacion))
    return [{"id": l.id, "empleado_id": l.empleado_id,
             "empleado": l.empleado.nombre if l.empleado else None,
             "cerrada": hora_argentina(l.cerrada).isoformat() if l.cerrada else None,
             # El día de la caja en que salió la plata, que puede no ser el del cierre.
             "pagado": hora_argentina(l.egreso.fecha if l.egreso else l.cerrada).date().isoformat(),
             "desde": l.desde, "hasta": l.hasta,
             "valor_hora": l.valor_hora, "comision_pct": l.comision_pct,
             "minutos_total": l.minutos_total, "minutos_comision": l.minutos_comision,
             "minutos_pagados": l.minutos_pagados,
             "depilacion": bool(l.depilacion), "recaudado": l.recaudado, "gastos": l.gastos,
             "total_comisiones": l.total_comisiones, "total_horas": l.total_horas,
             "total": l.total, "notas": l.notas, "parcial": bool(l.parcial),
             "descuentos": l.descuentos or 0, "total_fijo": l.total_fijo or 0,
             "egreso_numero": l.egreso.numero if l.egreso else None,
             "forma_pago": forma_de_egresos(l.egreso, db.get(models.Egreso, l.egreso2_id) if l.egreso2_id else None)}
            for l in q.order_by(models.Liquidacion.cerrada.desc()).limit(limite)]

@app.get("/api/sueldos/liquidaciones/{liq_id}")
def detalle_liquidacion(liq_id: int, user = Depends(usuario_actual),
                        quien = Depends(token_sueldo), db: Session = Depends(get_db)):
    """Qué se pagó en un cierre. Los números salen de la FOTO guardada, no de
    recalcular: si mañana se corrige un comprobante viejo, lo que ya se pagó
    tiene que seguir diciendo lo mismo que decía el día que se pagó."""
    liq = db.get(models.Liquidacion, liq_id)
    if not liq: raise HTTPException(404, "Esa liquidación no existe")
    permitir_sueldo(db, user, quien, liq.empleado_id)
    trabajos = (db.query(models.TrabajoComision)
                  .filter(models.TrabajoComision.liquidacion_id == liq.id)
                  .order_by(models.TrabajoComision.fecha).all())
    horas = (db.query(models.HoraTrabajada)
               .filter(models.HoraTrabajada.liquidacion_id == liq.id)
               .order_by(models.HoraTrabajada.fecha).all())
    # De qué ticket salió cada trabajo. El nombre de la clienta es el del
    # comprobante, como quedó impreso.
    ids = [t.linea_id for t in trabajos if t.linea_id]
    comp_de = dict(db.query(models.ComprobanteLinea.id, models.Comprobante)
                     .join(models.Comprobante, models.Comprobante.id == models.ComprobanteLinea.comprobante_id)
                     .filter(models.ComprobanteLinea.id.in_(ids)).all()) if ids else {}
    return {
        "id": liq.id, "empleado": liq.empleado.nombre if liq.empleado else None,
        "cerrada": hora_argentina(liq.cerrada).isoformat() if liq.cerrada else None,
        "desde": liq.desde, "hasta": liq.hasta,
        "valor_hora": liq.valor_hora, "comision_pct": liq.comision_pct,
        "minutos_total": liq.minutos_total, "minutos_comision": liq.minutos_comision,
        "minutos_pagados": liq.minutos_pagados,
        "depilacion": bool(liq.depilacion), "recaudado": liq.recaudado, "gastos": liq.gastos,
        "total_comisiones": liq.total_comisiones, "total_horas": liq.total_horas,
        "total": liq.total, "notas": liq.notas, "parcial": bool(liq.parcial),
        "descuentos": liq.descuentos or 0, "total_fijo": liq.total_fijo or 0,
        "egreso_numero": liq.egreso.numero if liq.egreso else None,
        "forma_pago": forma_de_egresos(liq.egreso, db.get(models.Egreso, liq.egreso2_id) if liq.egreso2_id else None),
        "hasta_original": liq.hasta_original, "corregido_por": liq.corregido_por,
        "corregido_motivo": liq.corregido_motivo,
        "corregido_en": hora_argentina(liq.corregido_en).isoformat() if liq.corregido_en else None,
        "se_puede_recortar": es_dueno(user) and _es_el_ultimo_pago(db, liq),
        "movimientos": [mov_dict(m) for m in db.query(models.MovimientoSueldo)
                        .filter(models.MovimientoSueldo.liquidacion_id == liq.id)
                        .order_by(models.MovimientoSueldo.fecha)],
        "dias": [{"fecha": h.fecha, "minutos": h.minutos or 0, "tandas": tandas_de(h),
                  "falta": bool(h.falta)} for h in horas],
        "trabajos": [{"fecha": t.fecha, "nombre": t.nombre, "cantidad": t.cantidad or 1,
                      "minutos": t.minutos or 0, "base": t.base or 0, "comision": t.comision or 0,
                      "suelto": t.linea_id is None,
                      "numero": c.numero if c else None,
                      "cliente": c.cliente_nombre if c else None}
                     for t in trabajos for c in [comp_de.get(t.linea_id)]]}

# ---------- correr para atrás el `hasta` de un pago ----------
# Se pagó un día de más. Esos días vuelven a pendiente y lo que se cobró por
# ellos queda como adelanto: la plata ya salió del cajón, y el arqueo de ese día
# no se toca.

def _es_el_ultimo_pago(db, liq) -> bool:
    if liq.depilacion or not liq.hasta: return False
    ultimo = (db.query(models.Liquidacion)
                .filter(models.Liquidacion.empleado_id == liq.empleado_id,
                        _no_depi(models.Liquidacion.depilacion))
                .order_by(models.Liquidacion.hasta.desc(), models.Liquidacion.id.desc()).first())
    return ultimo is not None and ultimo.id == liq.id

def recorte_de_pago(db, liq, hasta: str) -> dict:
    """Cuánto baja un pago si termina en `hasta`, contado con la foto del cierre.

    No recalcula lo que queda: los días que se quedan se pagaron con los valores
    de ese día y así siguen. Solo resta lo que se había contado de los que salen.
    """
    if not _es_el_ultimo_pago(db, liq):
        raise HTTPException(400, "Solo se corrige el último pago de cada una: los de antes ya tienen otro pago encima")
    try:
        date.fromisoformat(hasta)
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    if hasta >= liq.hasta: raise HTTPException(400, "El día nuevo va antes del que tenía")
    if liq.desde and hasta < liq.desde: raise HTTPException(400, "Así el pago queda vacío")
    filas = lambda M: (db.query(M).filter(M.liquidacion_id == liq.id, M.fecha > hasta).all())
    horas, trabajos, movs = filas(models.HoraTrabajada), filas(models.TrabajoComision), filas(models.MovimientoSueldo)
    # Igual que el resumen: un trabajo sin duración no se había sumado.
    listos = [t for t in trabajos if (t.minutos or 0) > 0]
    vh = liq.valor_hora or 0
    minutos_pagados = plata_horas = 0
    for h in horas:
        if not h.minutos: continue
        mt = sum(t.minutos for t in listos if t.fecha == h.fecha)
        pagados = max(h.minutos - mt, 0)
        minutos_pagados += pagados
        plata_horas += round(pagados * vh / 60)
    comisiones = sum(t.comision or 0 for t in listos)
    fijo = 0
    viernes = sum(1 for i in range((date.fromisoformat(liq.hasta) - date.fromisoformat(hasta)).days)
                  if (date.fromisoformat(hasta) + timedelta(days=i + 1)).weekday() == 4)
    if viernes and liq.total_fijo:
        por_semana = liq.empleado.fijo_semanal or 0
        if not por_semana or viernes * por_semana > liq.total_fijo:
            raise HTTPException(400, "Ese día deja afuera un viernes del fijo por semana, y no se sabe con qué fijo se pagó")
        fijo = viernes * por_semana
    descuentos = sum(m.monto for m in movs)
    de_mas = comisiones + plata_horas + fijo - descuentos
    if de_mas < 0:
        raise HTTPException(400, "Los adelantos o productos de esos días son más que lo trabajado: le correspondía más, no menos")
    if liq.total - de_mas <= 0:
        raise HTTPException(400, "Así el pago queda en cero")
    return {"hasta": hasta, "total": liq.total - de_mas, "de_mas": de_mas,
            "dias": sorted({x.fecha for x in [*horas, *listos] if x.fecha}),
            "_filas": (horas, trabajos, movs, listos),
            "_restas": {"minutos_total": sum(h.minutos or 0 for h in horas),
                        "minutos_comision": sum(t.minutos for t in listos),
                        "minutos_pagados": minutos_pagados, "total_comisiones": comisiones,
                        "total_horas": plata_horas, "total_fijo": fijo, "descuentos": descuentos}}

def _publico(r): return {k: v for k, v in r.items() if not k.startswith("_")}

@app.get("/api/sueldos/liquidaciones/{liq_id}/recortes")
def recortes_de_pago(liq_id: int, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Los días en que podría terminar el pago, del más nuevo al más viejo, con lo que cambia."""
    liq = db.get(models.Liquidacion, liq_id)
    if not liq: raise HTTPException(404, "Esa liquidación no existe")
    if not _es_el_ultimo_pago(db, liq): return []
    salida, f = [], date.fromisoformat(liq.hasta) - timedelta(days=1)
    tope = date.fromisoformat(liq.desde) if liq.desde else f - timedelta(days=13)
    while f >= tope and len(salida) < 4:
        try:
            r = _publico(recorte_de_pago(db, liq, f.isoformat()))
            # Un día que da la misma cuenta que el de después (la pelu cerrada) no es otra opción.
            if not salida or r["total"] != salida[-1]["total"]: salida.append(r)
        except HTTPException:
            pass
        f -= timedelta(days=1)
    return salida

class RecortarIn(BaseModel):
    hasta: str
    motivo: str | None = None

@app.post("/api/sueldos/liquidaciones/{liq_id}/recortar")
def recortar_pago(liq_id: int, datos: RecortarIn, user = Depends(solo_dueno), db: Session = Depends(get_db)):
    liq = db.get(models.Liquidacion, liq_id)
    if not liq: raise HTTPException(404, "Esa liquidación no existe")
    texto = exigir_motivo(datos.motivo)
    # Trabada hasta el commit, como al pagar: dos correcciones juntas restarían dos veces.
    db.query(models.Empleado).filter(models.Empleado.id == liq.empleado_id).with_for_update().all()
    r = recorte_de_pago(db, liq, datos.hasta)
    horas, trabajos, movs, _ = r["_filas"]
    for x in [*horas, *trabajos, *movs]:
        x.liquidacion_id = None
    for t in trabajos:
        t.base = t.comision = None
    for campo, resta in r["_restas"].items():
        setattr(liq, campo, (getattr(liq, campo) or 0) - resta)
    liq.total_fijo = liq.total_fijo or None
    liq.total = r["total"]
    emp = liq.empleado
    if r["de_mas"]:
        _de_mas_como_adelanto(db, liq, emp, r["de_mas"], user)
    liq.hasta_original = liq.hasta_original or liq.hasta
    liq.hasta = datos.hasta
    liq.corregido_por = user.get("usuario")
    liq.corregido_motivo = texto
    liq.corregido_en = fecha_hora_now_utc().replace(tzinfo=None)
    if liq.egreso:
        liq.egreso.concepto = f"Sueldo {emp.nombre} ({_dm(liq.desde)} a {_dm(liq.hasta)})"
    db.commit()
    return _publico(r)

def _de_mas_como_adelanto(db, liq, emp, monto: int, user):
    """Parte los egresos del pago: lo cobrado de más pasa a un adelanto, con la
    misma fecha y forma. El cajón de ese día sigue sumando lo mismo."""
    e1 = liq.egreso
    if not e1: raise HTTPException(400, "Ese pago no tiene egreso en la caja: no hay de dónde sacar el adelanto")
    e2 = db.get(models.Egreso, liq.egreso2_id) if liq.egreso2_id else None
    partes, resto = [], monto
    # En un mixto sale primero de la transferencia: el efectivo es lo que se contó en mano.
    for e in [x for x in (e2, e1) if x]:
        toma = min(resto, e.monto)
        if not toma: break
        if toma == e.monto:
            liq.egreso2_id = None
            e.concepto = f"Adelanto {emp.nombre}"
            nuevo = e
        else:
            e.monto -= toma
            nuevo = models.Egreso(numero=siguiente_numero_egreso(db), fecha=e.fecha, tipo=e.tipo,
                                  concepto=f"Adelanto {emp.nombre}", monto=toma,
                                  forma_pago=e.forma_pago, privado=e.privado)
            db.add(nuevo); db.flush()
        nuevo.notas = f"Cobrado de más en el sueldo: era hasta el {_dm(liq.hasta)}"
        partes.append(nuevo)
        resto -= toma
    partes.sort(key=lambda e: e.forma_pago != "Efectivo")
    efectivo = sum(e.monto for e in partes if e.forma_pago == "Efectivo")
    mixto = len(partes) == 2
    db.add(models.MovimientoSueldo(
        empleado_id=emp.id, tipo="adelanto", fecha=hora_argentina(e1.fecha).date().isoformat(),
        monto=monto, forma_pago="Mixto" if mixto else partes[0].forma_pago,
        efectivo=efectivo if mixto else None,
        egreso_id=partes[0].id, egreso2_id=partes[1].id if mixto else None,
        usuario=user.get("usuario")))

@app.get("/api/empleados")
def listar_empleados(todos: bool = False, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    q = db.query(models.Empleado)
    if not todos:
        q = q.filter(models.Empleado.activo == True)
    # El código y el valor hora solo para la dueña: la lista la pide también el
    # desplegable de facturar, que está abierto todo el día.
    dueno = es_dueno(user)
    return [{"id": e.id, "nombre": e.nombre, "activo": bool(e.activo),
             "cobra_sueldo": bool(e.cobra_sueldo),
             "tiene_pin": bool(e.codigo or e.pin_hash),
             "codigo": e.codigo if dueno else None,
             "valor_hora": e.valor_hora if dueno else None,
             "fijo_semanal": e.fijo_semanal if dueno else None}
            for e in q.order_by(models.Empleado.nombre)]

@app.post("/api/empleados")
def crear_empleado(e: EmpleadoIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    nombre = nombre_propio(e.nombre.strip())
    if not nombre: raise HTTPException(400, "Falta el nombre")
    ya = db.query(models.Empleado).filter(models.Empleado.nombre == nombre).first()
    if ya:
        # Volver a darlo de alta reactiva al que estaba: si no, el nombre único
        # choca y la dueña no entiende por qué no puede agregar a alguien que ve
        # que no está en la lista.
        if ya.activo: raise HTTPException(400, "Ese empleado ya está en la lista")
        ya.activo = True; db.commit(); return {"id": ya.id, "reactivado": True}
    # La que se agrega viene a trabajar: cobra sueldo, y el valor hora se le pone en Sueldos.
    nuevo = models.Empleado(nombre=nombre, cobra_sueldo=True)
    db.add(nuevo); db.commit(); db.refresh(nuevo)
    return {"id": nuevo.id, "reactivado": False}

@app.put("/api/empleados/{emp_id}")
def editar_empleado(emp_id: int, cambios: EmpleadoEdit, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    e = db.get(models.Empleado, emp_id)
    if not e: raise HTTPException(404, "Empleado no existe")
    if cambios.nombre is not None:
        nombre = nombre_propio(cambios.nombre.strip())
        if not nombre: raise HTTPException(400, "Falta el nombre")
        otro = db.query(models.Empleado).filter(models.Empleado.nombre == nombre,
                                                models.Empleado.id != emp_id).first()
        if otro: raise HTTPException(400, "Ya hay un empleado con ese nombre")
        # Arrastra, como los tipos de egreso: el nombre del peluquero es una
        # clasificación, no lo que se le dijo al cliente. Si no arrastrara, un
        # comprobante viejo quedaría a nombre de alguien que ya no existe.
        _renombrar_en(db, models.Comprobante.peluquero, e.nombre, nombre)
        _renombrar_en(db, models.Turno.peluquero, e.nombre, nombre)
        e.nombre = nombre
    if cambios.cobra_sueldo is not None:
        e.cobra_sueldo = cambios.cobra_sueldo
        # La que no cobra sueldo no tiene valor hora: no queda uno viejo dando vueltas.
        if not e.cobra_sueldo: e.valor_hora = e.fijo_semanal = e.fijo_desde = None
    if cambios.valor_hora is not None:
        if not e.cobra_sueldo:
            raise HTTPException(400, f"{e.nombre} no cobra sueldo: tildalo primero")
        if not 0 <= cambios.valor_hora <= 10_000_000:
            raise HTTPException(400, "Ese valor hora no parece un número real")
        e.valor_hora = cambios.valor_hora
    if cambios.fijo_semanal is not None:
        if not e.cobra_sueldo:
            raise HTTPException(400, f"{e.nombre} no cobra sueldo: tildalo primero")
        if not 0 <= cambios.fijo_semanal <= 100_000_000:
            raise HTTPException(400, "Ese monto no parece un número real")
        # Rige desde la semana en que se pone: las de antes se pagaron como se pagaron.
        if cambios.fijo_semanal and not e.fijo_semanal:
            e.fijo_desde = ciclo_de(hoy_argentina())[0].isoformat()
        e.fijo_semanal = cambios.fijo_semanal or None
        if not e.fijo_semanal: e.fijo_desde = None
    if cambios.activo is not None:
        e.activo = cambios.activo
    db.commit(); return {"ok": True}

@app.delete("/api/empleados/{emp_id}")
def borrar_empleado(emp_id: int, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Da de baja, no borra: sus comprobantes y liquidaciones tienen que poder leerse.

    Volver a darlo de alta es cargarlo de nuevo con el mismo nombre, que el POST
    lo reactiva en vez de chocar con el repetido.
    """
    e = _empleado_o_404(db, emp_id)
    # Si nunca hizo nada, se borra de verdad: un nombre mal tipeado, o alguien
    # que se cargó dos veces, no tiene por qué quedar para siempre en una lista
    # de baja que hay que leer todos los días. Si tiene historia no se puede: sus
    # comprobantes dicen su nombre y sus liquidaciones apuntan a esta fila.
    usos = (db.query(models.Comprobante).filter(models.Comprobante.peluquero == e.nombre).count()
            + db.query(models.Turno).filter(models.Turno.peluquero == e.nombre).count()
            + db.query(models.Venta).filter(models.Venta.peluquero == e.nombre).count()
            + db.query(models.TrabajoComision).filter(models.TrabajoComision.empleado_id == e.id).count()
            + db.query(models.HoraTrabajada).filter(models.HoraTrabajada.empleado_id == e.id).count()
            + db.query(models.Liquidacion).filter(models.Liquidacion.empleado_id == e.id).count())
    if usos:
        e.activo = False
        db.commit()
        return {"ok": True, "borrado": False, "usos": usos}
    db.delete(e); db.commit()
    return {"ok": True, "borrado": True, "usos": 0}

@app.put("/api/config/sueldos")
def set_config_sueldos(datos: SueldosConfigIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Los dos números de la depilación: el pago a la ayudante y quién la lleva."""
    def guardar(clave, valor):
        fila = db.query(models.Config).filter_by(clave=clave).first()
        if fila: fila.valor = str(valor)
        else: db.add(models.Config(clave=clave, valor=str(valor)))
    if datos.pago_ayudante is not None:
        if datos.pago_ayudante < 0: raise HTTPException(400, "El pago no puede ser negativo")
        guardar("pago_ayudante", datos.pago_ayudante)
    if datos.depi_a_cargo is not None:
        nombre = datos.depi_a_cargo.strip()
        # Tiene que ser alguien de la lista: guardado un nombre que no existe, el
        # día quedaría a cargo de nadie y el reparto no le aparecería a ninguna.
        if nombre and not db.query(models.Empleado).filter(
                models.Empleado.nombre == nombre, models.Empleado.activo == True).first():
            raise HTTPException(400, "Esa empleada no está en la lista")
        guardar("depi_a_cargo", nombre)
    db.commit()
    return {"ok": True, "pago_ayudante": pago_ayudante(db), "depi_a_cargo": depi_por_defecto(db)}

@app.get("/api/alias")
def listar_alias(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    return [{"id": a.id, "nombre": a.nombre}
            for a in db.query(models.Alias).filter(models.Alias.activo == True)]

@app.post("/api/alias")
def crear_alias(a: NombreIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    existe = db.query(models.Alias).filter(models.Alias.nombre == a.nombre.strip()).first()
    if existe:
        existe.activo = True; db.commit(); return {"id": existe.id}
    nuevo = models.Alias(nombre=a.nombre.strip())
    db.add(nuevo); db.commit(); db.refresh(nuevo); return {"id": nuevo.id}

@app.put("/api/alias/{alias_id}")
def editar_alias(alias_id: int, cambios: NombreEdit, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    a = db.get(models.Alias, alias_id)
    if not a: raise HTTPException(404, "Alias no existe")
    nombre = cambios.nombre.strip()
    if not nombre: raise HTTPException(400, "Falta el alias")
    otro = db.query(models.Alias).filter(models.Alias.nombre == nombre,
                                         models.Alias.id != alias_id).first()
    if otro: raise HTTPException(400, "Ya hay un alias con ese nombre")
    # Arrastra: es la cuenta a la que entró la plata, y si cambia el alias uno
    # quiere ver el nombre nuevo también en los cobros de antes.
    _renombrar_en(db, models.Pago.alias, a.nombre, nombre)
    a.nombre = nombre
    db.commit(); return {"ok": True}

@app.delete("/api/alias/{alias_id}")
def borrar_alias(alias_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    a = db.get(models.Alias, alias_id)
    if not a: raise HTTPException(404, "Alias no existe")
    a.activo = False; db.commit(); return {"ok": True}

# ---------- clientes ----------
def _cliente_json(c):
    """Cliente en JSON para API. No incluye fecha de creación ni activo."""
    return {"id": c.id, "nombre": c.nombre, "telefono": c.telefono, "alias": c.alias,
            "notas": c.notas, "direccion": c.direccion, "dni": c.dni}


@app.get("/api/clientes")
def listar_clientes(q: str | None = None, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    query = db.query(models.Cliente).filter(models.Cliente.activo == True)
    if q:
        # El mismo criterio que el buscador del historial: sin acentos y sin
        # mayúsculas. Que las dos búsquedas de la app se porten distinto sería
        # peor que si las dos fueran estrictas.
        query = query.filter(or_(_busca(models.Cliente.nombre, q.strip()),
                                 _busca(models.Cliente.telefono, q.strip())))
    return [_cliente_json(c) for c in query.order_by(models.Cliente.nombre)]

@app.post("/api/clientes")
def crear_cliente(cli: ClienteIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    nombre = nombre_propio(cli.nombre)
    if not nombre:
        raise HTTPException(400, "El nombre no puede estar vacío")
    exigir_largo(nombre, LARGO_CLIENTE, "El nombre")
    # ¿ya existe un cliente activo con ese nombre? (sin distinguir mayúsculas)
    existe = db.query(models.Cliente).filter(
        func.lower(models.Cliente.nombre) == nombre.lower(),
        models.Cliente.activo == True
    ).first()
    if existe:
        raise HTTPException(409, "Ya existe un cliente con ese nombre")
    nuevo = models.Cliente(
        nombre=nombre,
        telefono=(cli.telefono or "").strip() or None,
        alias=(cli.alias or "").strip() or None,
        notas=(cli.notas or "").strip() or None,
        direccion=(cli.direccion or "").strip() or None,
        dni=(cli.dni or "").strip() or None)
    db.add(nuevo); db.commit(); db.refresh(nuevo); return {"id": nuevo.id}

@app.get("/api/clientes/deudas")
def deudas_clientes(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Saldo por cliente, solo de los que deben. Va ANTES de /{cliente_id}: las rutas fijas primero."""
    deudas = {}
    for t, saldo in tickets_con_deuda(db, solo_con_cliente=True):
        deudas[t.cliente_id] = deudas.get(t.cliente_id, 0) + saldo
    return [{"cliente_id": k, "saldo": v} for k, v in deudas.items()]

def tickets_con_deuda(db, solo_con_cliente: bool = False) -> list:
    """[(ticket, saldo)] de los tickets activos que deben algo, en pocas consultas."""
    # 1) cuánto se pagó por comprobante — UNA query agregada, la suma la hace la base
    pagado_por_comp = dict(
        db.query(models.Pago.comprobante_id,
                 func.sum(func.coalesce(models.Pago.saldado, models.Pago.monto)))
          .filter(_pago_cuenta())
          .group_by(models.Pago.comprobante_id).all())

    # 2) todos los tickets — UNA query, con líneas y extras incluidos
    q = db.query(models.Comprobante).filter(models.Comprobante.tipo == "ticket",
                                            models.Comprobante.activo == True)
    if solo_con_cliente:
        q = q.filter(models.Comprobante.cliente_id != None)
    tickets = con_relaciones(q).all()

    # 3) filtro barato: total_final nunca supera la lista transfer más los cargos
    # de arriba (extra viejo y extras), salvo con un descuento negativo. Los que lo
    # pasan necesitan el cálculo fino, y sus pagos se traen todos juntos.
    def techo(t):
        return ((t.total_lista or 0) + (t.extra_dificultad or 0)
                + sum(max(e.monto or 0, 0) for e in t.extras))
    candidatos = [t for t in tickets
                  if (t.descuento_pct or 0) < 0 or pagado_por_comp.get(t.id, 0) < techo(t)]
    pagos_map = pagos_por_comprobante(db, candidatos)
    con_deuda = []
    for t in candidatos:
        saldo = estado_comprobante(db, t, pagos_map)["saldo"]
        if saldo > 0: con_deuda.append((t, saldo))
    return con_deuda

@app.get("/api/clientes/{cliente_id}")
def ver_cliente(cliente_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    c = db.get(models.Cliente, cliente_id)
    if not c or not c.activo: raise HTTPException(404, "Cliente no existe")
    return _cliente_json(c)

@app.put("/api/clientes/{cliente_id}")
def editar_cliente(cliente_id: int, cambios: ClienteEdit, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    c = db.get(models.Cliente, cliente_id)
    if not c: raise HTTPException(404, "Cliente no existe")
    if cambios.nombre is not None:
        nombre = nombre_propio(cambios.nombre)
        if not nombre: raise HTTPException(400, "El nombre no puede quedar vacío")
        exigir_largo(nombre, LARGO_CLIENTE, "El nombre")
        existe = db.query(models.Cliente).filter(
            func.lower(models.Cliente.nombre) == nombre.lower(),
            models.Cliente.activo == True,
            models.Cliente.id != cliente_id
        ).first()
        if existe: raise HTTPException(409, "Ya existe un cliente con ese nombre")
        c.nombre = nombre
    if cambios.telefono is not None: c.telefono = cambios.telefono.strip() or None
    if cambios.alias is not None: c.alias = cambios.alias.strip() or None
    if cambios.notas is not None: c.notas = cambios.notas.strip() or None
    if cambios.direccion is not None: c.direccion = cambios.direccion.strip() or None
    if cambios.dni is not None: c.dni = cambios.dni.strip() or None
    if cambios.activo is not None: c.activo = cambios.activo
    db.commit(); return {"ok": True}

@app.delete("/api/clientes/{cliente_id}")
def borrar_cliente(cliente_id: int, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    c = db.get(models.Cliente, cliente_id)
    if not c: raise HTTPException(404, "Cliente no existe")

    comps = con_relaciones(db.query(models.Comprobante).filter(
        models.Comprobante.cliente_id == cliente_id,
        models.Comprobante.tipo == "ticket",
        models.Comprobante.activo == True)).all()
    pagos_map = pagos_por_comprobante(db, comps)
    deuda = sum(est["saldo"] for comp in comps
                if (est := estado_comprobante(db, comp, pagos_map))["saldo"] > 0)
    if deuda > 0:
        raise HTTPException(409, f"No se puede eliminar: {c.nombre} debe ${deuda:,}".replace(",", "."))

    c.activo = False; db.commit(); return {"ok": True}

@app.get("/api/clientes/{cliente_id}/cuenta")
def cuenta_cliente(cliente_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    cli = db.get(models.Cliente, cliente_id)
    if not cli or not cli.activo: raise HTTPException(404, "Cliente no existe")
    # Trae tickets Y presupuestos. Solo los tickets suman al saldo: un presupuesto
    # todavía no es una deuda, es un precio que se pasó.
    comps = con_relaciones(db.query(models.Comprobante).filter(
        models.Comprobante.cliente_id == cliente_id,
        models.Comprobante.activo == True
    )).order_by(models.Comprobante.fecha.desc()).all()
    pagos_map = pagos_por_comprobante(db, comps)
    presus = [c.id for c in comps if c.tipo == "presupuesto"]
    convertidos = {} if not presus else dict(db.query(
        models.Comprobante.convertido_de, models.Comprobante.numero).filter(
        models.Comprobante.convertido_de.in_(presus), models.Comprobante.activo == True))
    out = []; saldo_total = 0
    for comp in comps:
        est = estado_comprobante(db, comp, pagos_map)
        if comp.tipo == "ticket" and est["saldo"] > 0: saldo_total += est["saldo"]
        conv = convertidos.get(comp.id) if comp.tipo == "presupuesto" else None
        out.append({"id": comp.id, "tipo": comp.tipo, "numero": comp.numero, "fecha": comp.fecha.isoformat(),
                    # Para saber si la hora de `fecha` es real o es el mediodía
                    # que se le pone a un servicio anotado de otro día.
                    "anotado_despues": anotado_despues(comp),
                    "descuento_nombre": comp.descuento_nombre, "descuento_pct": comp.descuento_pct,
                    "total_transfer": est["total_transfer"], "desc_efectivo": est["desc_efectivo"],
                    "subtotal": est["subtotal"], "desc_jubilado": est["desc_jubilado"],
                    "total_final": est["total_final"], "pagado": est["pagado"],
                    "ingresado": est["ingresado"], "cobrado": est["cobrado"], "convertido_a": conv,
                    "depilacion": bool(comp.depilacion),
                    "forma_pago": forma_comprobante(db, comp, pagos_map), "forma_origen": comp.forma_pago or "cuenta",
                    "saldo": est["saldo"], "estado": est["estado"],
                    "total_efectivo": est["total_efectivo"], "saldo_efectivo": est["saldo_efectivo"]})
    return {"cliente": _cliente_json(cli),
            "saldo_total": saldo_total, "comprobantes": out}

@app.get("/api/clientes/{cliente_id}/proximo-turno")
def proximo_turno(cliente_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    hoy = hora_argentina(fecha_hora_now_utc()).strftime("%Y-%m-%d")
    t = db.query(models.Turno).filter(
        models.Turno.cliente_id == cliente_id,
        models.Turno.activo == True,
        models.Turno.fecha >= hoy
    ).order_by(models.Turno.fecha, models.Turno.hora).first()
    if not t: return {"turno": None}
    return {"turno": {"fecha": t.fecha, "hora": t.hora, "servicio": t.servicio, "es_hoy": t.fecha == hoy}}

# ---------- catalogo (admin: dueña y empleado) ----------
def _no_es_sena(nombre: str):
    """Una seña no es un ítem, ni del catálogo ni suelto en un ticket.

    Cargada como ítem SUMA al ticket en vez de descontar: es un cobro de
    peluquería con otro nombre. Por palabra y no el nombre entero: "Seña turno".
    """
    if re.search(r"\bsenas?\b", _plano(nombre)):
        raise HTTPException(400, "La seña no es un ítem: se toma con \"+ Seña\" en Facturar "
                                 "o en Depilación, y se descuenta sola al cobrar.")

@app.post("/api/items")
def crear_item(item: ItemIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    _no_es_sena(item.nombre)
    exigir_largo(item.nombre, LARGO_NOMBRE, "El nombre")
    exigir_largo(item.categoria, LARGO_NOMBRE, "La categoría")
    precio = item.precio
    if item.precio_transfer:
        # El mismo lector que el script de la lista: busca el efectivo que vuelve
        # a dar ESE transfer, porque el 10% de ida y el 1,1111 de vuelta no son
        # inversas exactas. Un precio que no cierra no se guarda: en el papel
        # saldría un número distinto del que dice la lista del local.
        from cargar_depilacion import efectivo_de
        precio = efectivo_de(item.precio_transfer)
        if not precio:
            raise HTTPException(400, f"Con {item.precio_transfer} no cierra la cuenta "
                                     "de las dos listas. Probá con un precio redondo.")
    if precio <= 0: raise HTTPException(400, "Falta el precio")
    exigir_precio_real(precio, item.nombre.strip())
    con_comision = bool(item.es_comision and item.comision_pct) and not item.es_depilacion
    if con_comision: exigir_dueno_comision(user)
    nuevo = models.Item(categoria=item.categoria.strip(), nombre=item.nombre.strip(),
                        precio=precio, precio_transfer=calcular_transfer(precio),
                        es_producto=item.es_producto, es_comision=con_comision,
                        es_depilacion=item.es_depilacion,
                        duracion_min=validar_duracion(item.duracion_min),
                        comision_pct=validar_pct(item.comision_pct) if con_comision else None)
    db.add(nuevo); db.commit(); db.refresh(nuevo); return {"id": nuevo.id}

# Antes que /api/items/{item_id}: si no, "lote" se lee como un id y rebota con 422.
@app.put("/api/items/lote")
def editar_items_lote(datos: ItemsLoteIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Subir precios o mover de categoría a varios: se guardan todos o ninguno."""
    if not datos.items: raise HTTPException(400, "No hay nada para guardar")
    if len(datos.items) > 500: raise HTTPException(400, "Son demasiados de una vez")
    if len({x.id for x in datos.items}) != len(datos.items): raise HTTPException(400, "Hay un ítem repetido")
    # Primero se revisan todos y después se toca: un error a la mitad no deja nada escrito.
    items = []
    for x in datos.items:
        item = db.get(models.Item, x.id)
        if not item: raise HTTPException(404, "Uno de los ítems ya no existe")
        if x.precio is not None:
            if x.precio <= 0: raise HTTPException(400, f"El precio de {item.nombre} tiene que ser mayor a 0")
            exigir_precio_real(x.precio, item.nombre)
        if x.categoria is not None:
            exigir_largo(x.categoria, LARGO_NOMBRE, "La categoría")
            if not x.categoria.strip(): raise HTTPException(400, "Falta la categoría")
        items.append((item, x))
    for item, x in items:
        if x.precio is not None:
            item.precio = x.precio
            item.precio_transfer = calcular_transfer(x.precio)
        if x.categoria is not None: item.categoria = x.categoria.strip()
    db.commit()
    return {"ok": True, "cambiados": len(datos.items)}

@app.put("/api/items/{item_id}")
def editar_item(item_id: int, cambios: ItemEdit, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    item = db.get(models.Item, item_id)
    if not item: raise HTTPException(404, "Item no existe")
    if cambios.categoria is not None:
        exigir_largo(cambios.categoria, LARGO_NOMBRE, "La categoría")
        item.categoria = cambios.categoria.strip()
    if cambios.nombre is not None:
        _no_es_sena(cambios.nombre)
        exigir_largo(cambios.nombre, LARGO_NOMBRE, "El nombre")
        item.nombre = cambios.nombre.strip()
    if cambios.precio is not None:
        exigir_precio_real(cambios.precio, item.nombre)
        item.precio = cambios.precio
        item.precio_transfer = calcular_transfer(cambios.precio)
    if cambios.activo is not None: item.activo = cambios.activo
    if cambios.es_comision is not None or cambios.comision_pct is not None:
        if cambios.es_comision is False or (cambios.comision_pct is not None and cambios.comision_pct <= 0):
            nuevo = None
        else:
            nuevo = cambios.comision_pct if cambios.comision_pct is not None else item.comision_pct
            if not nuevo: raise HTTPException(400, "Poné el porcentaje de la comisión")
        # Solo frena si cambia: una pantalla vieja manda los dos campos aunque no los toque.
        if nuevo != (pct_de(item) or None):
            exigir_dueno_comision(user)
            poner_comision(item, nuevo)
    # Marcar un ítem como depilación lo saca de las comisiones y lo mete en el
    # reparto del día. Desmarcarlo es lo contrario, y en los dos casos cambia lo
    # que está pendiente: lo ya cerrado no, que guarda su propia foto.
    if cambios.es_depilacion is not None:
        item.es_depilacion = cambios.es_depilacion
        if item.es_depilacion: poner_comision(item, None)
    # Se puede corregir después de creado. Es una casilla que se tilda al pasar y
    # hasta ahora no había forma de destildarla: un servicio marcado producto
    # descuenta stock en cada venta, y quedaba descontando para siempre. No toca
    # nada hacia atrás; cambia de la próxima venta en adelante.
    if cambios.es_producto is not None: item.es_producto = cambios.es_producto
    if cambios.duracion_min is not None: item.duracion_min = validar_duracion(cambios.duracion_min)
    db.commit(); return {"ok": True}

def validar_duracion(minutos: int | None) -> int | None:
    if not minutos: return None
    if not 0 < minutos <= 12 * 60: raise HTTPException(400, "La duración va de 1 minuto a 12 horas")
    return minutos

def exigir_dueno_comision(user):
    """La comisión es plata de las empleadas: la cambia la dueña, en Sueldos."""
    if not es_dueno(user):
        raise HTTPException(403, "La comisión la cambia la dueña, en Sueldos")

def validar_pct(pct: int) -> int:
    if not 0 < pct <= 100: raise HTTPException(400, "La comisión va de 1 a 100%")
    return pct

def poner_comision(item, pct: int | None):
    """Sin número, el servicio no paga comisión. Lo pendiente se recalcula; lo
    cerrado no, que guarda su propia foto."""
    item.es_comision = bool(pct)
    item.comision_pct = validar_pct(pct) if pct else None

@app.put("/api/comisiones")
def cambiar_comisiones(datos: ComisionesIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """La misma comisión para varios servicios juntos. La depilación no va: se reparte."""
    if datos.pct: validar_pct(datos.pct)
    items = db.query(models.Item).filter(models.Item.id.in_(datos.ids)).all() if datos.ids else []
    if len(items) != len(set(datos.ids)): raise HTTPException(404, "Algún servicio no existe")
    if any(i.es_depilacion for i in items):
        raise HTTPException(400, "La depilación no paga comisión: se reparte la sesión")
    for i in items: poner_comision(i, datos.pct)
    db.commit(); return {"ok": True, "cambiados": len(items)}

@app.delete("/api/items/{item_id}")
def borrar_item(item_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    item = db.get(models.Item, item_id)
    if not item: raise HTTPException(404, "Item no existe")
    item.activo = False; db.commit(); return {"ok": True}

@app.put("/api/categorias")
def renombrar_categoria(datos: RenombrarCat, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    exigir_largo(datos.nuevo, LARGO_NOMBRE, "La categoría")
    if not datos.nuevo.strip(): raise HTTPException(400, "Falta el nombre de la categoría")
    n = db.query(models.Item).filter(models.Item.categoria == datos.viejo).update(
        {models.Item.categoria: datos.nuevo.strip()})
    db.commit(); return {"actualizados": n}

# ---------- formas de pago ----------
"""Las dos formas de pago que no se renombran ni se borran.

   Son los nombres con los que la app hace cuentas: el arqueo compara
   `pago.forma_pago == "Efectivo"`. Sin ellas los pagos salen con la forma vacía
   y el arqueo miente sin avisar. Agregar formas nuevas sigue siendo libre.
"""
FORMAS_FIJAS = ("Efectivo", "Transferencia")

def forma_de_pago(db, texto: str | None) -> str:
    """La forma de pago escrita como en la lista, o 400.

    El arqueo compara el texto exacto: un "efectivo" en minúscula entraba a la
    caja pero no al efectivo esperado, y una seña así tapaba como transferencia.
    """
    t = (texto or "").strip()
    if not t: raise HTTPException(400, "Falta la forma de pago")
    for fija in FORMAS_FIJAS:
        if t.lower() == fija.lower(): return fija
    f = (db.query(models.FormaPago)
           .filter(func.lower(models.FormaPago.nombre) == t.lower(), models.FormaPago.activo == True)
           .first())
    if not f: raise HTTPException(400, f'"{t}" no es una forma de pago de la lista')
    return f.nombre

@app.get("/api/formas")
def listar_formas(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    return [{"id": f.id, "nombre": f.nombre, "fija": f.nombre in FORMAS_FIJAS}
            for f in db.query(models.FormaPago).filter(models.FormaPago.activo == True)]

@app.post("/api/formas")
def crear_forma(forma: FormaIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    nombre = forma.nombre.strip()
    if not nombre: raise HTTPException(400, "Falta el nombre")
    existe = db.query(models.FormaPago).filter(models.FormaPago.nombre == nombre).first()
    if existe: existe.activo = True; db.commit(); return {"id": existe.id}
    nueva = models.FormaPago(nombre=nombre)
    db.add(nueva); db.commit(); db.refresh(nueva); return {"id": nueva.id}

@app.put("/api/formas/{forma_id}")
def editar_forma(forma_id: int, cambios: NombreEdit, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    f = db.get(models.FormaPago, forma_id)
    if not f: raise HTTPException(404, "Forma no existe")
    if f.nombre in FORMAS_FIJAS:
        raise HTTPException(400, f'"{f.nombre}" no se puede renombrar: la caja hace cuentas con ese nombre.')
    nombre = cambios.nombre.strip()
    if not nombre: raise HTTPException(400, "Falta el nombre")
    if nombre in FORMAS_FIJAS:
        raise HTTPException(400, f'"{nombre}" está reservado.')
    otra = db.query(models.FormaPago).filter(models.FormaPago.nombre == nombre,
                                             models.FormaPago.id != forma_id).first()
    if otra: raise HTTPException(400, "Ya hay una forma de pago con ese nombre")
    # Se arrastra a los pagos ya cobrados: la forma de pago es una clasificación,
    # y con dos nombres para lo mismo el desglose de la caja queda partido en dos.
    _renombrar_en(db, models.Pago.forma_pago, f.nombre, nombre)
    _renombrar_en(db, models.Egreso.forma_pago, f.nombre, nombre)
    f.nombre = nombre
    db.commit(); return {"ok": True}

@app.delete("/api/formas/{forma_id}")
def borrar_forma(forma_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    f = db.get(models.FormaPago, forma_id)
    if not f: raise HTTPException(404, "Forma no existe")
    if f.nombre in FORMAS_FIJAS:
        raise HTTPException(400, f'"{f.nombre}" no se puede eliminar: sin ella el arqueo de caja deja de dar.')
    f.activo = False; db.commit(); return {"ok": True}

"""Renombrar arrastra o no hacia atrás según qué sea el nombre.

   Los tipos de egreso, los alias y las formas de pago son una CLASIFICACIÓN y
   se arrastran, o la caja muestra dos renglones para lo mismo. Los descuentos y
   los ajustes por ítem salieron impresos, así que no se tocan hacia atrás.
"""
# ---------- log de stock ----------
def log_stock(db, item, tipo, cambio, motivo, usuario="sistema"):
    antes = item.stock_actual or 0
    db.add(models.MovimientoStock(
        item_id=item.id, tipo=tipo, antes=antes,
        despues=antes + cambio, cambio=cambio,
        motivo=motivo, usuario=usuario))

# ---------- comprobantes ----------
"""Historial paginado: el recorte lo hace la base, en dos caminos.

   Ordenar por fecha o por número se resuelve en SQL. Los filtros que dependen
   del saldo y el orden por monto no: esa cuenta sale de estado_comprobante(), y
   escribirla también en SQL serían dos versiones de la cuenta de la plata.
"""
TOPE_PAGINA = 200          # techo por si alguien pide una página enorme a mano

# Ordenar por estas dos es barato: son columnas de la tabla. Por cliente y por
# monto hay que calcular o comparar en Python, y por eso caen al camino largo.
ORDEN_SQL = {"fecha": models.Comprobante.fecha, "numero": models.Comprobante.numero}
ESTADOS_LISTA = ("todos", "deuda", "convertidos", "sinconvertir", "anulados")

def _sin_acentos(s: str) -> str:
    """Para ordenar nombres como los ordena una persona: "Núñez" al lado de
    "Nuñez", no después de todo. Es el equivalente del sensitivity:"base" que
    usaba el localeCompare de la pantalla."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", (s or "").lower())
                   if unicodedata.category(c) != "Mn")

@app.get("/api/comprobantes")
def listar_comprobantes(tipo: str | None = None,
                        desde: str | None = None, hasta: str | None = None,
                        q: str | None = None, numero: str | None = None,
                        estado: str = "todos",
                        orden: str = "fecha", desc: bool = True,
                        de: str = "pelu", sesion_id: int | None = None,
                        limite: int = 60, offset: int = 0,
                        _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    limite = max(1, min(limite, TOPE_PAGINA))
    offset = max(0, offset)
    if estado not in ESTADOS_LISTA: estado = "todos"

    # Los anulados son una lista aparte: en las demás no están, y en esta están solos
    base = db.query(models.Comprobante).filter(models.Comprobante.activo == (estado != "anulados"))
    # Peluquería y depilación son dos historiales distintos, como son dos
    # facturaciones distintas. El default es peluquería: el historial de siempre
    # tiene que seguir mostrando lo de siempre y nada más.
    if de == "depi": base = base.filter(models.Comprobante.depilacion == True)
    elif de != "todo": base = base.filter(_no_depi(models.Comprobante.depilacion))
    if sesion_id is not None: base = base.filter(models.Comprobante.sesion_id == sesion_id)
    if tipo: base = base.filter(models.Comprobante.tipo == tipo)
    # Cuántos hay en total sin ningún filtro de los de la pantalla: es el "de N"
    # del resumen ("23 de 1.412"), y se cuenta acá porque después la query se
    # ensucia con los filtros.
    total_sin_filtros = base.count()

    # Ventana de fechas. Van por _rango_dia porque `desde` y `hasta` son días
    # ARGENTINOS y lo guardado es UTC: sin esto, "hasta el 7" se comía lo
    # facturado el 7 después de las 21:00, que en UTC ya es el 8.
    if desde:
        try: base = base.filter(models.Comprobante.fecha >= _rango_dia(date.fromisoformat(desde[:10]))[0])
        except ValueError: raise HTTPException(400, "Fecha 'desde' inválida (se espera AAAA-MM-DD)")
    if hasta:
        try: base = base.filter(models.Comprobante.fecha < _rango_dia(date.fromisoformat(hasta[:10]))[1])
        except ValueError: raise HTTPException(400, "Fecha 'hasta' inválida (se espera AAAA-MM-DD)")

    if q and q.strip():
        # Sin acentos y sin mayúsculas de los dos lados: "nunez" encuentra a
        # "Núñez", que es como se tipea entre cliente y cliente.
        base = base.filter(_busca(models.Comprobante.cliente_nombre, q.strip()))
    if numero and numero.strip():
        # Mismo criterio que tenía la pantalla: "12" encuentra el 12, el 120 y el
        # 312. Se compara como texto, así que el número va casteado.
        base = base.filter(func.cast(models.Comprobante.numero, String).like(f"%{numero.strip()}%"))

    # ¿Alcanza con SQL, o hay que calcular el estado de cada uno?
    por_saldo = estado not in ("todos", "anulados") or orden not in ORDEN_SQL

    if not por_saldo:
        total = base.count()
        col = ORDEN_SQL[orden]
        # El desempate SIEMPRE por número descendente, igual que en la pantalla:
        # sin él, dos comprobantes del mismo día se pueden cambiar de lugar entre
        # una página y la siguiente, y alguno aparece dos veces o ninguna.
        orden_sql = [col.desc() if desc else col.asc(), models.Comprobante.numero.desc()]
        comps = (con_relaciones(base).order_by(*orden_sql).limit(limite).offset(offset).all())
        return _pagina_comprobantes(db, comps, total, total_sin_filtros, None)

    # Camino largo: se calcula el estado de todo lo que pasó los filtros de SQL.
    todos = con_relaciones(base).all()
    pagos_map = pagos_por_comprobante(db, todos)
    convertidos = _convertidos_de(db, [c.id for c in todos])

    filas = []
    for comp in todos:
        est = estado_comprobante(db, comp, pagos_map)
        conv = convertidos.get(comp.id) if comp.tipo == "presupuesto" else None
        if estado == "deuda" and not (est["saldo"] > 0): continue
        if estado == "convertidos" and not conv: continue
        if estado == "sinconvertir" and conv: continue
        filas.append((comp, est, conv))

    clave = {
        "fecha":   lambda f: f[0].fecha,
        "numero":  lambda f: f[0].numero,
        # El mismo número que muestra la tarjeta (montoDeTarjeta en escpos.js): la
        # seña no es plata de mostrador, salvo que haya tapado la cuenta entera.
        "monto":   lambda f: _monto_tarjeta(f[0], f[1]),
        "cliente": lambda f: _sin_acentos(f[0].cliente_nombre or "Mostrador"),
    }.get(orden, lambda f: f[0].fecha)
    # Dos pasadas en vez de una clave compuesta: el desempate por número va
    # siempre descendente, dé para donde dé el orden principal.
    filas.sort(key=lambda f: f[0].numero, reverse=True)
    filas.sort(key=clave, reverse=desc)

    total = len(filas)
    # La deuda del período, para el resumen del filtro. Se suma sobre TODO lo que
    # coincide, no sobre la página: "12 con deuda · $340.000" tiene que ser la
    # deuda de los doce, no la de los que se están viendo.
    deuda = sum(f[1]["saldo"] for f in filas if f[1]["saldo"] > 0) if estado == "deuda" else None
    recorte = filas[offset:offset + limite]
    return _pagina_comprobantes(db, [f[0] for f in recorte], total, total_sin_filtros, deuda,
                                precalculado={f[0].id: (f[1], f[2]) for f in recorte})

def _anulacion(comp) -> dict:
    """Quién, cuándo y por qué, para un comprobante anulado. Pisa el estado: el
    saldo de un anulado no es deuda de nadie."""
    if comp.activo: return {}
    return {"estado": "anulado", "anulado_por": comp.anulado_por, "anulado_motivo": comp.anulado_motivo,
            "anulado_en": comp.anulado_en.isoformat() if comp.anulado_en else None}

def _monto_tarjeta(comp, est) -> int:
    """Lo que muestra la tarjeta del historial. Gemelo de montoDeTarjeta() en escpos.js:
    con otro número, ordenar por monto pondría arriba un ticket que la lista muestra en $0."""
    mostrador = est["cobrado"] + max(est["saldo"], 0)
    if mostrador == 0 and est["total_final"] > 0 and comp.tipo == "ticket":
        return est["total_final"]
    return mostrador

def _convertidos_de(db, ids) -> dict:
    """{id del presupuesto: número del ticket en que se convirtió}."""
    if not ids: return {}
    salida = {}
    for i in range(0, len(ids), 500):        # el tope de parámetros de SQLite
        for origen, num in db.query(models.Comprobante.convertido_de, models.Comprobante.numero)\
                             .filter(models.Comprobante.convertido_de.in_(ids[i:i+500]),
                                     models.Comprobante.activo == True):
            salida[origen] = num
    return salida

def _pagina_comprobantes(db, comps, total, total_sin_filtros, deuda, precalculado=None):
    """Arma la respuesta de una página ya elegida.

    `precalculado` viene del camino largo, que ya calculó el estado de estos
    mismos comprobantes: sin él se calcularían dos veces."""
    pagos_map = pagos_por_comprobante(db, comps)
    convertidos = (None if precalculado is not None
                   else _convertidos_de(db, [c.id for c in comps if c.tipo == "presupuesto"]))
    # En qué estado está la sesión de depilación de cada uno: de eso depende si
    # todavía se puede anular. Una consulta para la página entera.
    ids_ses = {c.sesion_id for c in comps if c.sesion_id}
    cerradas = ({s.id for s in db.query(models.SesionDepilacion).filter(
                    models.SesionDepilacion.id.in_(ids_ses),
                    models.SesionDepilacion.cerrada.isnot(None))} if ids_ses else set())
    out = []
    for comp in comps:
        if precalculado is not None:
            est, conv = precalculado[comp.id]
        else:
            est = estado_comprobante(db, comp, pagos_map)
            conv = convertidos.get(comp.id) if comp.tipo == "presupuesto" else None
        out.append({"id": comp.id, "tipo": comp.tipo, "numero": comp.numero,
                    "fecha": comp.fecha.isoformat(), "cliente_nombre": comp.cliente_nombre, "cliente_id": comp.cliente_id,
                    "peluquero": comp.peluquero,
                    "total_lista": comp.total_lista, "extra_dificultad": comp.extra_dificultad,
                    "convertido_a": conv, "forma_pago": forma_comprobante(db, comp, pagos_map),
                    "forma_origen": comp.forma_pago or "cuenta", "anotado_despues": anotado_despues(comp),
                    "depilacion": bool(comp.depilacion),
                    "sesion_id": comp.sesion_id, "sesion_cerrada": comp.sesion_id in cerradas,
                    "vale": (vale_el_ticket(db, comp, est, pagos_map) if comp.depilacion
                             else est["total_final"]),
                    **est, **_anulacion(comp)})
    return {"comprobantes": out, "total": total, "total_sin_filtros": total_sin_filtros,
            "deuda_total": deuda}

@app.get("/api/comprobantes/proximo-numero")
def proximo_numero(tipo: str = "ticket", _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Qué número va a llevar el próximo. Para mostrarlo ANTES de crearlo.

    Va antes de /{comp_id}: FastAPI prueba las rutas en orden, y con esa primero
    "proximo-numero" se lee como un id y revienta al convertirlo a número.

    Es informativo: el definitivo se asigna al guardar y acá no se reserva nada.
    """
    return {"numero": siguiente_numero(db, tipo)}

@app.get("/api/comprobantes/{comp_id}")
def ver_comprobante(comp_id: int, anulado: bool = False, _ = Depends(usuario_actual),
                    db: Session = Depends(get_db)):
    # Un anulado se pide a propósito (`anulado=true`): el papel y Facturar no tienen que verlo
    comp = db.get(models.Comprobante, comp_id)
    if not comp or not (comp.activo or anulado): raise HTTPException(404, "Comprobante no existe")
    pagos = (db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id,
                                          _pago_cuenta())
               .order_by(models.Pago.fecha).all())
    # Con qué forma se tomó cada seña: de eso depende cuánto tapa de la cuenta, y
    # la pantalla la muestra por su valor de la lista de transferencia.
    ids_sena = [p.sena_id for p in pagos if p.sena_id]
    senas_de = ({s.id: s for s in db.query(models.Sena).filter(models.Sena.id.in_(ids_sena))}
                if ids_sena else {})
    formas_sena = {i: s.forma_pago for i, s in senas_de.items()}
    return {"id": comp.id, "tipo": comp.tipo, "numero": comp.numero, "fecha": comp.fecha.isoformat(),
        "anotado_despues": anotado_despues(comp),
        "cliente_id": comp.cliente_id, "cliente_nombre": comp.cliente_nombre, "peluquero": comp.peluquero,
        "descuento_pct": comp.descuento_pct, "descuento_nombre": comp.descuento_nombre,
        "mostrar_motivo": comp.mostrar_motivo, "forma_pago": comp.forma_pago, "total_lista": comp.total_lista, "extra_dificultad": comp.extra_dificultad,
        # precio_unit / precio_efectivo son los del catálogo; los "_final" ya llevan el
        # ajuste de la línea, así el ticket puede imprimir los dos y mostrar el descuento.
        "lineas": [{"nombre": l.nombre, "cantidad": l.cantidad, "precio_unit": l.precio_unit,
                    "precio_efectivo": l.precio_efectivo, "dificultad": l.dificultad, "subtotal": l.subtotal,
                    "ajuste_pct": l.ajuste_pct or 0, "ajuste_monto": l.ajuste_monto or 0,
                    "ajuste_nombre": l.ajuste_nombre,
                    "precio_unit_final": precio_con_ajuste(l.precio_unit, l.ajuste_pct, l.ajuste_monto),
                    "precio_efectivo_final": precio_con_ajuste(l.precio_efectivo, l.ajuste_pct, l.ajuste_monto)}
                   for l in comp.lineas],
        "extras": [{"concepto": e.concepto, "monto": e.monto} for e in comp.extras],
        "pagos": [{"id": p.id, "fecha": p.fecha.isoformat(), "monto": p.monto, "saldado": p.saldado,
                   "desc_aplicado": p.desc_aplicado, "forma_pago": p.forma_pago, "alias": p.alias,
                   "es_sena": p.sena_id is not None, "sena_forma": formas_sena.get(p.sena_id),
                   # Lo que esa seña tapó, en la lista de transferencia, para el papel.
                   "sena_valor": (None if p.sena_id is None
                                  else p.saldado if comp.forma_pago != "efectivo"
                                  else valor_en_transferencia(p.monto, senas_de[p.sena_id]))}
                  for p in pagos],
        # Los cobros anulados: los de un ticket anulado y los que se anularon
        # sueltos, que dejan al ticket debiendo y si no, no se ve por qué.
        "pagos_anulados": [
            {"fecha": p.fecha.isoformat(), "monto": p.monto, "forma_pago": p.forma_pago, "alias": p.alias,
             "es_sena": p.sena_id is not None, "anulado_por": p.anulado_por,
             "anulado_motivo": p.anulado_motivo,
             "anulado_en": p.anulado_en.isoformat() if p.anulado_en else None}
            for p in db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id,
                                                  models.Pago.anulado == True).order_by(models.Pago.fecha)],
        **estado_comprobante(db, comp), **_anulacion(comp)}

@app.post("/api/comprobantes")
def crear_comprobante(c: ComprobanteIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    # Si el pedido ya había llegado y lo que se perdió fue la respuesta, el
    # reintento trae la misma clave: se contesta lo que se creó esa vez.
    ya = _comprobante_por_clave(db, c.clave)
    if ya: return _repetido(db, ya, c)
    if c.tipo not in ("ticket", "presupuesto"): raise HTTPException(400, "Tipo inválido")
    if not c.lineas: raise HTTPException(400, "El comprobante no tiene líneas")
    for ln in c.lineas:
        if not ln.item_id: _no_es_sena(ln.nombre)
    for ex in c.extras: _no_es_sena(ex.concepto)
    nombre_cli = None
    if c.cliente_id:
        cli = db.get(models.Cliente, c.cliente_id)
        if not cli: raise HTTPException(404, "Cliente no existe")
        nombre_cli = cli.nombre
    elif c.cliente_nombre:
        # el nombre que queda en el comprobante también, si no el mismo cliente
        # aparece escrito distinto en el historial y en el papel impreso
        nombre_cli = nombre_propio(c.cliente_nombre) or None
    validar_numeros(c)
    ahora = fecha_hora_now_utc().replace(tzinfo=None)
    # Anotar un servicio con fecha de otro día mueve plata de una caja a otra,
    # así que es de la dueña. Se compara la fecha YA validada y no el texto que
    # llegó: fecha_del_servicio rebota un "2026-13-40" con un 400.
    fecha_serv = fecha_del_servicio(c.fecha, ahora)
    if not es_dueno(user) and hora_argentina(fecha_serv).date() != hoy_argentina():
        raise HTTPException(403, "Solo la dueña puede anotar un servicio de otro día")
    comp = models.Comprobante(
        tipo=c.tipo, numero=siguiente_numero(db, c.tipo),
        fecha=fecha_serv, cargado=ahora,
        cliente_id=c.cliente_id, cliente_nombre=nombre_cli, peluquero=c.peluquero,
        forma_pago=c.forma_pago,
        descuento_pct=c.descuento_pct or 0, descuento_nombre=c.descuento_nombre, mostrar_motivo=c.mostrar_motivo,
        clave=c.clave or None)
    db.add(comp)
    try:
        db.flush()
    except IntegrityError:
        # Los dos pedidos llegaron juntos: el otro ganó y este se descarta entero.
        db.rollback()
        ya = _comprobante_por_clave(db, c.clave)
        if not ya: raise
        return _repetido(db, ya, c)
    total = 0
    # Un comprobante es de depilación cuando TODAS sus líneas lo son. Todas y no
    # alguna: media mitad de cada cosa no se puede mandar entera ni al reparto ni
    # al historial de peluquería, y como la pantalla de depilación solo ofrece
    # zonas y Facturar no las ofrece, el caso no se puede armar sin querer.
    solo_depi = True
    for ln in c.lineas:
        # El precio guardado es el del catálogo; el subtotal ya lleva el ajuste de la línea,
        # así el ticket puede mostrar "precio de lista → precio ajustado" por unidad.
        # El ajuste es porcentaje O monto fijo, nunca los dos.
        ajuste = 0 if ln.ajuste_monto else (ln.ajuste_pct or 0)
        aj_monto = ln.ajuste_monto or 0
        hay_ajuste = bool(ajuste or aj_monto)
        motivo = (ln.ajuste_nombre or None) if hay_ajuste else None
        if(ln.item_id):
            item = db.get(models.Item, ln.item_id)
            if not item: raise HTTPException(404, f"Item {ln.item_id} no existe")
            # El comprobante se ancla SIEMPRE al precio transferencia (precio de referencia).
            # El descuento por efectivo se aplica al cobrar, no acá.
            precio = item.precio_transfer
            sub = precio_con_ajuste(precio, ajuste, aj_monto) * ln.cantidad
            total += sub
            db.add(models.ComprobanteLinea(comprobante_id=comp.id, item_id=item.id, nombre=item.nombre,
            cantidad=ln.cantidad, precio_unit=precio, precio_efectivo=item.precio,
            ajuste_pct=ajuste, ajuste_monto=aj_monto, ajuste_nombre=motivo, subtotal=sub,
            es_depilacion=bool(item.es_depilacion)))
            # El stock se mueve SOLO cuando hay venta. Un presupuesto es un precio
            # que se pasa, no mercadería que sale: si descontara, cada presupuesto
            # que no se concreta dejaría el inventario mal para siempre.
            if c.tipo == "ticket" and item.es_producto and item.stock_actual is not None:
                log_stock(db, item, "venta", -ln.cantidad, f"Comprobante #{comp.id}", user.get("usuario","?"))
                item.stock_actual -= ln.cantidad
            if not item.es_depilacion: solo_depi = False
        else:
            solo_depi = False
            precio = calcular_transfer(ln.precio_custom)
            sub = precio_con_ajuste(precio, ajuste, aj_monto) * ln.cantidad
            total += sub
            db.add(models.ComprobanteLinea(comprobante_id=comp.id, item_id=None, nombre=ln.nombre,
            cantidad=ln.cantidad, precio_unit=precio, precio_efectivo=ln.precio_custom,
            ajuste_pct=ajuste, ajuste_monto=aj_monto, ajuste_nombre=motivo, subtotal=sub))
    for ex in c.extras:
        concepto = (ex.concepto or "").strip()
        if not concepto or not ex.monto: continue
        db.add(models.ComprobanteExtra(comprobante_id=comp.id, concepto=concepto, monto=ex.monto))
    comp.total_lista = total
    comp.extra_dificultad = 0        # el extra por dificultad ya no existe
    comp.depilacion = solo_depi
    # De qué sesión es, puesto acá y no deducido de la fecha: un trabajo anotado
    # al otro día es de la sesión igual, y es el único lugar por el que pasan
    # todos los cobros de depilación.
    parte_previa = 0
    if solo_depi:
        ses_cobro = sesion_para_cobrar(db)
        # La foto de ANTES se toma con `sesion_id` todavía sin poner: es lo que
        # hace que este comprobante cuente. Y solo si la sesión ya tuvo un
        # cierre, que es cuando esto pasa a ser una corrección: en una jornada
        # normal sería una cuenta de más por cada cobro.
        if cierres_de_sesion(db, ses_cobro.id):
            parte_previa = cuenta_depilacion(db, ses_cobro)["parte_empleada"]
        comp.sesion_id = ses_cobro.id

    # El cobro, en el mismo pedido y en la misma transacción: o queda el ticket
    # cobrado o no queda nada.
    senas_usadas = 0
    if c.tipo == "ticket" and comp.cliente_id and c.aplicar_senas:
        db.flush()
        senas_usadas, _ = _aplicar_senas(db, comp)
    if c.tipo == "ticket" and c.cobrar:
        db.flush()
        saldo = estado_comprobante(db, comp)["saldo"]
        if saldo > 0:
            # El texto exacto, que es con el que el arqueo compara.
            forma = "Efectivo" if comp.forma_pago == "efectivo" else "Transferencia"
            db.add(models.Pago(comprobante_id=comp.id, monto=saldo, saldado=saldo,
                               fecha=comp.fecha, forma_pago=forma, desc_aplicado=0,
                               alias=c.alias if forma == "Transferencia" else None,
                               usuario=user.get("usuario")))
    if c.tipo == "ticket" and c.mixto:
        db.flush()
        _cobrar_mixto(db, comp, c.mixto, user)
    if c.tipo == "ticket" and c.deja:
        db.flush()
        _cobrar_deja(db, comp, c.deja, user)
    # Facturado dentro de una sesión que ya se había cerrado, esto es una
    # corrección: la cuenta sube y la diferencia se paga con otro cierre.
    if comp.sesion_id:
        ses_nueva = db.get(models.SesionDepilacion, comp.sesion_id)
        if ses_nueva:
            db.flush()
            anotar_correccion(db, ses_nueva, f"Se agregó el N-{comp.numero or 0:05d}",
                              parte_previa, user.get("usuario"))
    db.commit(); db.refresh(comp)
    return _comprobante_creado(db, comp)

def _cobrar_deja(db, comp, d: DejaIn, user):
    """Lo que deja hoy un ticket que queda a cuenta, en la transacción que lo crea.

    En efectivo tapa como efectivo (saldado_por_efectivo): pagando el resto también
    en efectivo, la suma da justo la lista de efectivo.
    """
    est = estado_comprobante(db, comp)
    if d.monto <= 0: raise HTTPException(400, "Poné cuánto deja")
    if d.forma not in ("efectivo", "transfer"): raise HTTPException(400, f'"{d.forma}" no es una forma de pago')
    efectivo = d.forma == "efectivo"
    tapa = saldado_por_efectivo(est, d.monto) if efectivo else d.monto
    if tapa >= est["saldo"]:
        raise HTTPException(400, "Con eso paga todo: cobralo entero, no a cuenta")
    db.add(models.Pago(comprobante_id=comp.id, monto=d.monto, saldado=tapa, fecha=comp.fecha,
                       forma_pago="Efectivo" if efectivo else "Transferencia",
                       alias=None if efectivo else d.alias, desc_aplicado=tapa - d.monto,
                       usuario=user.get("usuario")))

def _cobrar_mixto(db, comp, m: MixtoIn, user):
    """Los dos abonos del pago mixto, en la transacción que crea el ticket: o
    queda cobrado entero o no queda nada. La transferencia es lo que falte."""
    est = estado_comprobante(db, comp)
    if m.efectivo <= 0: raise HTTPException(400, "Poné cuánto paga en efectivo")
    saldado = saldado_por_efectivo(est, m.efectivo)
    if saldado >= est["saldo"]:
        raise HTTPException(400, "El efectivo cubre todo: cobralo en efectivo, no mixto")
    for monto, tapa, forma, alias in ((m.efectivo, saldado, "Efectivo", None),
                                      (est["saldo"] - saldado, est["saldo"] - saldado, "Transferencia", m.alias)):
        db.add(models.Pago(comprobante_id=comp.id, monto=monto, saldado=tapa, fecha=comp.fecha,
                           forma_pago=forma, alias=alias, desc_aplicado=tapa - monto,
                           usuario=user.get("usuario")))

def _comprobante_por_clave(db, clave):
    if not clave: return None
    return db.query(models.Comprobante).filter(models.Comprobante.clave == clave).first()

def _pesos(n: int) -> str:
    return f"${n:,}".replace(",", ".")

def _repetido(db, comp, c: ComprobanteIn) -> dict:
    """Lo que se contesta a un pedido con una clave que ya entró.

    Si es el mismo pedido, lo que se hizo esa vez. Si cambió algo en el medio
    —otra zona, otra clienta— o se anuló, 409: contestar "cobrado" con lo viejo
    haría creer que entró lo que está en la pantalla.
    """
    num = num_comprobante(comp)
    if not comp.activo:
        raise HTTPException(409, f"Ese cobro ya había entrado como {num} y después se anuló. "
                                 "Revisalo antes de cobrar de nuevo.")
    if _solo_cambio_la_forma(db, comp, c):
        comp.forma_pago = c.forma_pago
        db.commit()
        return _comprobante_creado(db, comp)
    if (not _mismo_pedido(comp, c) or (c.mixto and not _mismo_mixto(db, comp, c.mixto))
            or (c.forma_pago == "cuenta" and not _misma_deja(db, comp, c.deja))):
        total = estado_comprobante(db, comp)["total_final"]
        raise HTTPException(409, f"Ese cobro ya había entrado como {num} ({_pesos(total)}), "
                                 "con otros datos. Revisalo antes de cobrar de nuevo.")
    return _comprobante_creado(db, comp)

def _solo_cambio_la_forma(db, comp, c: ComprobanteIn) -> bool:
    """Se perdió la respuesta y la clienta dijo "te transfiero": es el mismo ticket.

    Sin respuesta no se imprimió ni se cobró nada, así que cambiarle la forma es
    lo que se haría a mano. Trabado: un abono en paralelo leería el saldo viejo.
    """
    # Depilación no: movería el reparto de la sesión. Y de otro día ya se le dijo la deuda.
    if (comp.tipo != "ticket" or comp.depilacion or c.mixto or c.deja
            or (comp.forma_pago or "") == (c.forma_pago or "")
            or hora_argentina(comp.cargado).date() != hoy_argentina()):
        return False
    _trabar_comprobante(db, comp.id)
    if db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id).count():
        return False
    return _mismo_pedido(comp, c, con_forma=False)

def _mismo_pedido(comp, c: ComprobanteIn, con_forma: bool = True) -> bool:
    """Si el comprobante guardado es el que pide `c`: lo que mueve plata, no el texto."""
    def de_lineas(lineas):
        return sorted((l[0] or 0, l[1], l[2], l[3], l[4] or 0) for l in lineas)
    pedidas = de_lineas(
        (ln.item_id, ln.cantidad, 0 if ln.ajuste_monto else (ln.ajuste_pct or 0),
         ln.ajuste_monto or 0, None if ln.item_id else ln.precio_custom) for ln in c.lineas)
    guardadas = de_lineas(
        (l.item_id, l.cantidad, l.ajuste_pct or 0, l.ajuste_monto or 0,
         None if l.item_id else l.precio_efectivo) for l in comp.lineas)
    extras_pedidos = sorted(((e.concepto or "").strip(), e.monto) for e in c.extras
                            if (e.concepto or "").strip() and e.monto)
    extras_guardados = sorted((e.concepto, e.monto) for e in comp.extras)
    return (comp.tipo == c.tipo and comp.cliente_id == c.cliente_id
            and (not con_forma or (comp.forma_pago or "") == (c.forma_pago or ""))
            and (comp.descuento_pct or 0) == (c.descuento_pct or 0)
            and pedidas == guardadas and extras_pedidos == extras_guardados)

def _misma_deja(db, comp, d: DejaIn | None) -> bool:
    """Si lo que dejó a cuenta es lo que pide el reintento. Sin comparar, "Dejar a
    cuenta" y después "Deja ahora $9.000" contestaba lo viejo y esa plata no se anotaba."""
    pagos = [(p.monto, p.forma_pago, p.alias or None) for p in db.query(models.Pago).filter(
                 models.Pago.comprobante_id == comp.id, models.Pago.sena_id.is_(None), _pago_cuenta())]
    if not d: return not pagos
    forma = "Efectivo" if d.forma == "efectivo" else "Transferencia"
    return pagos == [(d.monto, forma, None if forma == "Efectivo" else (d.alias or None))]

def _mismo_mixto(db, comp, m: MixtoIn) -> bool:
    pagos = db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id, _pago_cuenta()).all()
    return (any(p.forma_pago == "Efectivo" and p.monto == m.efectivo for p in pagos)
            and any(p.forma_pago == "Transferencia" and (p.alias or None) == (m.alias or None) for p in pagos))

def vale_el_ticket(db, comp, est, pagos_por_comp=None) -> int:
    """Lo que vale el ticket como lo dice el papel: la seña, lo que se pagó en
    el mostrador y lo que falta."""
    por_comp = pagos_por_comp if pagos_por_comp is not None else pagos_por_comprobante(db, [comp])
    return est["total_final"] + diferencia_de_senas({comp.id: por_comp.get(comp.id, [])})

def _comprobante_creado(db, comp) -> dict:
    est = estado_comprobante(db, comp)
    senas_usadas = db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id,
                                                models.Pago.sena_id.isnot(None),
                                                _pago_cuenta()).count()
    return {"id": comp.id, "numero": comp.numero, "tipo": comp.tipo,
            "fecha": comp.fecha.isoformat(), "anotado_despues": anotado_despues(comp),
            "total_final": est["total_final"], "saldo": est["saldo"],
            "vale": vale_el_ticket(db, comp, est), "senas_usadas": senas_usadas}

@app.post("/api/comprobantes/{comp_id}/pagos")
def registrar_pago(comp_id: int, pago: PagoIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    # Trabado hasta el commit: dos abonos al mismo tiempo leerían el mismo saldo
    # y pasarían los dos el tope.
    comp = _trabar_comprobante(db, comp_id)
    if not comp or not comp.activo: raise HTTPException(404, "Comprobante no existe")
    if pago.clave:
        ya = db.query(models.Pago).filter(models.Pago.clave == pago.clave).first()
        if ya:
            # Lo mismo que con el comprobante: solo si es el mismo abono.
            entro = f"{_pesos(ya.monto)} en {ya.forma_pago}"
            if ya.comprobante_id != comp.id:
                raise HTTPException(409, "Esa clave de cobro es de otro comprobante")
            if ya.anulado:
                raise HTTPException(409, f"Ese abono ya había entrado ({entro}) y después se anuló. "
                                         "Revisalo antes de cobrar de nuevo.")
            if ya.monto != pago.monto or (ya.forma_pago or "").lower() != (pago.forma_pago or "").strip().lower():
                raise HTTPException(409, f"Ese abono ya había entrado ({entro}), con otro monto o "
                                         "forma. Revisalo antes de cobrar de nuevo.")
            return estado_comprobante(db, comp)
    if comp.tipo != "ticket": raise HTTPException(400, "Solo se cobran tickets, no presupuestos")
    est = estado_comprobante(db, comp)
    if pago.monto <= 0: raise HTTPException(400, "El monto debe ser positivo")
    forma = forma_de_pago(db, pago.forma_pago)
    # Cuánto de la cuenta tapa este pago lo calcula SIEMPRE el backend: con el
    # 'saldado' de la pantalla, $1 podía cancelar una deuda de $20.000.
    if pago.descuento_efectivo:
        if forma != "Efectivo":
            raise HTTPException(400, "El descuento de efectivo es solo para pagos en efectivo")
        tope = est["saldo_efectivo"]
        saldado = saldado_por_efectivo(est, pago.monto)
    else:
        tope = est["saldo"]
        saldado = pago.monto
    if est["saldo"] <= 0: raise HTTPException(400, "Este ticket no debe nada")
    if pago.monto > tope:
        raise HTTPException(400, f"Supera el saldo pendiente (${tope:,})".replace(",", "."))
    desc = saldado - pago.monto   # descuento en pesos (0 si no hubo)

    """Qué día de caja le toca a esta plata.

    Un abono que CIERRA la venta pertenece al día del servicio; uno que SALDA una
    deuda vieja, al día en que entra la plata. Lo dice la pantalla con
    `del_servicio`; la fecha sale de `comp.fecha` y nunca del cliente.
    """
    fecha_pago = comp.fecha if pago.del_servicio else fecha_hora_now_utc().replace(tzinfo=None)
    db.add(models.Pago(comprobante_id=comp.id, monto=pago.monto, saldado=saldado,
                       fecha=fecha_pago,
                       forma_pago=forma, alias=pago.alias, desc_aplicado=desc,
                       # Quién lo cobró. Sin esto, un cobro mal cargado no tiene
                       # a quién preguntarle qué pasó.
                       usuario=user.get("usuario"), clave=pago.clave or None))
    db.commit(); return estado_comprobante(db, comp)

def _trabar_comprobante(db, comp_id: int):
    """El comprobante, trabado para los demás pedidos hasta el commit.

    En SQLite no hace nada, pero ahí las escrituras ya van de a una.
    """
    return (db.query(models.Comprobante).filter(models.Comprobante.id == comp_id)
              .populate_existing().with_for_update().first())

@app.delete("/api/comprobantes/{comp_id}")
def anular_comprobante(comp_id: int, motivo: str = "", user = Depends(usuario_actual),
                       db: Session = Depends(get_db)):
    """Anula un comprobante con su plata. Las mismas reglas que anular un cobro.

    No borra nada: el comprobante y sus cobros quedan marcados con quién, cuándo
    y por qué, y los cobros salen en la caja de su día como anulados.
    """
    # Trabado: un cobro que entrara en el medio quedaría vivo sobre un anulado.
    comp = _trabar_comprobante(db, comp_id)
    if not comp: raise HTTPException(404, "Ese comprobante no existe")
    # Ya anulado no es lo mismo que no existe: lo que pasa es que la pantalla
    # quedó dibujada de antes, y "no existe" no le dice a nadie que ya está hecho.
    if not comp.activo: raise HTTPException(409, "Ese servicio ya estaba anulado")
    cobros = db.query(models.Pago).filter(models.Pago.comprobante_id == comp.id, _pago_cuenta()).all()
    # Un presupuesto no movió plata: no hay caja de otro día que cuidar.
    if comp.tipo == "ticket":
        exigir_poder_anular(db, user, comp.fecha, comp)
        # Una deuda vieja saldada hoy tiene la plata en otro día que el servicio.
        for p in cobros:
            exigir_poder_anular(db, user, p.fecha, comp)
    m = exigir_motivo(motivo)
    # De una sesión de depilación cerrada no se saca nada: el reparto ya se
    # liquidó y sacarle un ticket le cambiaría la cuenta a lo que se pagó. Es la
    # misma regla que para los gastos de la sesión.
    ses_corr, parte_antes = None, 0
    if comp.sesion_id:
        ses = db.get(models.SesionDepilacion, comp.sesion_id)
        if ses and ses.cerrada:
            raise HTTPException(409, f"La sesión #{ses.numero} ya se cerró: no se puede anular esto")
        if ses:
            ses_corr = ses
            parte_antes = cuenta_depilacion(db, ses)["parte_empleada"]
    senas_del_ticket = [p.sena_id for p in cobros if p.sena_id]
    # Marcados y no borrados: un cobro que ya estaba anulado conserva su motivo,
    # y el abono de una seña queda como el rastro de dónde estuvo aplicada.
    ahora = fecha_hora_now_utc().replace(tzinfo=None)
    for p in cobros:
        p.anulado, p.anulado_por, p.anulado_en = True, user.get("usuario"), ahora
        p.anulado_motivo = f"Se anuló el {num_comprobante(comp)}: {m}"
    if senas_del_ticket:
        db.query(models.Sena).filter(models.Sena.id.in_(senas_del_ticket)).update(
            {"comprobante_id": None}, synchronize_session=False)
    # Las señas que se habían aplicado vuelven a quedar a favor de la clienta.
    # Sin esto la seña quedaba apuntando a un comprobante anulado: no sumaba
    # como pago de nada y tampoco volvía a aparecer como disponible, así que la
    # plata se le perdía sin que nada avisara.
    db.query(models.Sena).filter(models.Sena.comprobante_id == comp.id).update(
        {"comprobante_id": None}, synchronize_session=False)
    # Se devuelve stock solo de los tickets: el presupuesto nunca lo descontó,
    # así que devolverlo estaría inventando mercadería.
    if comp.tipo == "ticket":
        for l in comp.lineas:
            if l.item_id:
                it = db.get(models.Item, l.item_id)
                if it and it.es_producto and it.stock_actual is not None:
                    log_stock(db, it, "anulacion", l.cantidad, f"Anulación comprobante #{comp.id}", "sistema")
                    it.stock_actual += l.cantidad
    comp.activo = False
    comp.anulado_por, comp.anulado_motivo, comp.anulado_en = user.get("usuario"), m, ahora
    # Si era de una sesión que ya se había cerrado, esto es una corrección y
    # queda anotada: tres semanas después nadie se acuerda de qué ticket se sacó.
    # `antes` se tomó arriba, con el comprobante todavía activo.
    if ses_corr:
        db.flush()              # que la cuenta de después ya no lo vea
        anotar_correccion(db, ses_corr, f"Se anuló el N-{comp.numero or 0:05d}",
                          parte_antes, user.get("usuario"))
    db.commit()
    return {"ok": True}

@app.delete("/api/pagos/{pago_id}")
def anular_pago(pago_id: int, motivo: str = "", user = Depends(usuario_actual),
                db: Session = Depends(get_db)):
    """Anula un cobro mal cargado. El comprobante vuelve a quedar con saldo pendiente.

    No borra la fila: la marca. El cobro deja de contar en la caja y en los
    reportes, pero el día sigue pudiendo explicar qué pasó y quién lo hizo.
    """
    p = db.get(models.Pago, pago_id)
    if not p: raise HTTPException(404, "Pago no existe")
    # Ya anulado no es lo mismo que no existe: casi siempre es una pantalla
    # dibujada de antes, y "no existe" no le dice a nadie que ya está hecho.
    if p.anulado: raise HTTPException(409, "Ese cobro ya estaba anulado")
    exigir_poder_anular(db, user, p.fecha, p.comprobante)
    m = exigir_motivo(motivo)
    # Si el abono venía de una seña, la seña vuelve a quedar a favor de la
    # clienta: anulado el abono, no salda nada y sin esto tampoco volvía a
    # aparecer como disponible. Es lo mismo que hace anular el comprobante.
    if p.sena_id:
        db.query(models.Sena).filter(models.Sena.id == p.sena_id).update(
            {"comprobante_id": None}, synchronize_session=False)
    p.anulado = True
    p.anulado_por = user.get("usuario")
    p.anulado_motivo = m
    p.anulado_en = fecha_hora_now_utc().replace(tzinfo=None)
    db.commit(); return {"ok": True}

@app.delete("/api/pagos/{pago_id}/definitivo")
def borrar_pago(pago_id: int, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Borra de verdad un cobro YA anulado. Solo la dueña.

    Pide que esté anulado primero a propósito: el quién y el por qué viven en la
    fila y no hay tabla de auditoría, así que borrar en un paso no dejaría nada
    escrito. Anular y después borrar deja el motivo asentado en el medio.
    """
    p = db.get(models.Pago, pago_id)
    if not p: raise HTTPException(404, "Pago no existe")
    if not p.anulado:
        raise HTTPException(409, "Primero hay que anularlo con un motivo; después se borra")
    db.delete(p); db.commit(); return {"ok": True}

@app.post("/api/comprobantes/{comp_id}/convertir")
def convertir_a_ticket(comp_id: int, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    presu = _trabar_comprobante(db, comp_id)
    if not presu or not presu.activo: raise HTTPException(404, "Comprobante no existe")
    if presu.tipo != "presupuesto": raise HTTPException(400, "Solo se convierten presupuestos")
    # Un ticket anulado no cuenta: el presupuesto vuelve a quedar para convertir.
    ya = db.query(models.Comprobante).filter(models.Comprobante.convertido_de == presu.id,
                                             models.Comprobante.activo == True).first()
    if ya: raise HTTPException(400, "Este presupuesto ya fue convertido")
    ticket = models.Comprobante(
        tipo="ticket", numero=siguiente_numero(db, "ticket"),
        cliente_id=presu.cliente_id, cliente_nombre=presu.cliente_nombre, peluquero=presu.peluquero,
        # A cuenta y no la forma del presupuesto: nace como deuda, en la lista de
        # transferencia, y pagada en efectivo sale el precio de efectivo
        # (saldado_por_efectivo). Con "efectivo" copiado, pagarla por
        # transferencia se cobraba a precio de efectivo.
        forma_pago="cuenta",
        descuento_pct=presu.descuento_pct, descuento_nombre=presu.descuento_nombre,
        mostrar_motivo=presu.mostrar_motivo, total_lista=presu.total_lista,
        extra_dificultad=presu.extra_dificultad, convertido_de=presu.id)
    db.add(ticket); db.flush()
    for l in presu.lineas:
        # Ojo: hay que copiar TAMBIÉN precio_efectivo y el ajuste de la línea. Sin
        # precio_efectivo el ticket convertido queda sin lista efectivo y el descuento
        # por pago en efectivo sale mal calculado.
        db.add(models.ComprobanteLinea(comprobante_id=ticket.id, item_id=l.item_id, nombre=l.nombre,
            cantidad=l.cantidad, precio_unit=l.precio_unit, precio_efectivo=l.precio_efectivo,
            ajuste_pct=l.ajuste_pct or 0, ajuste_monto=l.ajuste_monto or 0,
            ajuste_nombre=l.ajuste_nombre, dificultad=l.dificultad, subtotal=l.subtotal,
            es_depilacion=bool(l.es_depilacion)))
    for e in presu.extras:
        db.add(models.ComprobanteExtra(comprobante_id=ticket.id, concepto=e.concepto, monto=e.monto))
    # Recién acá sale la mercadería: el presupuesto no había tocado el stock.
    for l in presu.lineas:
        if not l.item_id: continue
        item = db.get(models.Item, l.item_id)
        if item and item.es_producto and item.stock_actual is not None:
            log_stock(db, item, "venta", -l.cantidad,
                      f"Presupuesto P-{presu.numero:05d} → ticket #{ticket.id}", user.get("usuario","?"))
            item.stock_actual -= l.cantidad
    db.commit(); db.refresh(ticket)
    return {"id": ticket.id, "numero": ticket.numero}


# ---------- ventas (cualquier usuario logueado) ----------




# ---------- egresos ----------
"""Egresos privados: no salen en la lista del empleado ni suman en SU caja.

   Se marcan por la casilla al cargarlos o porque el tipo está marcado privado.
   Uno cargado POR el empleado nunca es privado, aunque tipee un nombre
   reservado: esconderle lo que él mismo anotó le deja el arqueo sin explicación.
"""
def _tipo_privado(db, nombre: str | None) -> bool:
    if not nombre: return False
    t = db.query(models.TipoEgreso).filter(models.TipoEgreso.nombre == nombre.strip()).first()
    return bool(t and t.privado)

def _ve_el_egreso(user, e) -> bool:
    return es_dueno(user) or not e.privado

@app.post("/api/egresos")
def crear_egreso(e: EgresoIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    # FOTO: se decide una sola vez, al cargar, según quién carga y qué tipo eligió.
    # Después no se recalcula: un egreso que anotó el empleado le tiene que seguir
    # apareciendo aunque la dueña marque ese tipo como privado el mes que viene.
    privado = es_dueno(user) and _tipo_privado(db, e.tipo)
    # Con fecha de otro día, igual que un comprobante: el gasto de un día se
    # anota cuando se acuerdan, y el del día de depilación entra en el reparto de
    # ESE día. Cargado hoy, la cuenta de ese día le queda alta a la empleada.
    ahora = fecha_hora_now_utc().replace(tzinfo=None)
    fecha = fecha_del_servicio(e.fecha, ahora, "un gasto")
    # Mover plata de una caja a otra es de la dueña, como en el comprobante.
    if not es_dueno(user) and hora_argentina(fecha).date() != hoy_argentina():
        raise HTTPException(403, "Solo la dueña puede anotar un gasto de otro día")
    # Un egreso es plata que SALE. El negativo existe —el ajuste de una sesión que
    # vuelve al cajón— pero lo escribe el cierre, no este formulario: acá un "-"
    # de más es un ingreso que nadie cargó, y mueve el arqueo sin avisar.
    if e.monto <= 0: raise HTTPException(400, "El monto tiene que ser mayor que cero")
    eg = models.Egreso(numero=siguiente_numero_egreso(db),
                       tipo=e.tipo, concepto=e.concepto, monto=e.monto,
                       forma_pago=forma_de_pago(db, e.forma_pago or "Efectivo"), notas=e.notas, privado=privado,
                       fecha=fecha)
    db.add(eg); db.commit(); db.refresh(eg)
    return {"id": eg.id, "numero": eg.numero, "privado": privado}

@app.get("/api/egresos/dia")
def egresos_dia(user = Depends(usuario_actual), db: Session = Depends(get_db)):
    ini, fin = _rango_dia(hoy_argentina())
    es = egresos_para(db, user, db.query(models.Egreso).filter(
        models.Egreso.fecha >= ini, models.Egreso.fecha < fin))[::-1]
    return [{"id": e.id, "hora": hora_argentina(e.fecha).strftime("%H:%M"), "tipo": e.tipo, "concepto": e.concepto,
             "monto": e.monto, "forma_pago": e.forma_pago, "privado": bool(e.privado),
             "numero": e.numero, "resumen": bool(getattr(e, "resumen", False))} for e in es]

@app.put("/api/egresos/{egreso_id}")
def editar_egreso(egreso_id: int, cambios: EgresoEdit, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    e = db.get(models.Egreso, egreso_id)
    # Un egreso que no ve tampoco lo puede tocar, y se contesta 404 y no 403:
    # un "no podés" ya sería confirmarle que ese egreso existe.
    if not e or not _ve_el_egreso(user, e): raise HTTPException(404, "Egreso no existe")
    if not _puede_modificar(user, e.fecha):
        raise HTTPException(403, "Solo el dueño puede editar egresos de otros días")
    if (motivo := _es_de_una_sesion(db, e)): raise HTTPException(409, motivo)
    if cambios.tipo is not None: e.tipo = cambios.tipo
    if cambios.concepto is not None: e.concepto = cambios.concepto
    if cambios.monto is not None:
        # Corregir el monto no cambia de qué lado está: un egreso es plata que
        # sale y un ajuste de sesión es plata que vuelve.
        if cambios.monto == 0 or (cambios.monto < 0) != ((e.monto or 0) < 0):
            raise HTTPException(400, "El monto no puede ser cero ni cambiar de signo")
        e.monto = cambios.monto
    if cambios.forma_pago is not None: e.forma_pago = forma_de_pago(db, cambios.forma_pago)
    if cambios.notas is not None: e.notas = cambios.notas
    # Editar NO reclasifica. Antes, un egreso cuyo tipo hubiera pasado a privado
    # se volvía privado al guardar cualquier corrección, la hiciera quien la
    # hiciera: el empleado corregía el monto de un egreso suyo y ese egreso
    # desaparecía de su propia caja, con el arqueo bajando sin explicación.
    db.commit()
    # Cuando la foto y el tipo dejaron de coincidir, se avisa en vez de
    # emparejarlos por las nuestras: la dueña decide si ese egreso viejo tiene
    # que pasar a privado, y para eso lo mueve a un tipo privado.
    desacuerdo = es_dueno(user) and bool(e.privado) != _tipo_privado(db, e.tipo)
    return {"ok": True, "privado": bool(e.privado), "desacuerda_con_el_tipo": desacuerdo}

@app.delete("/api/egresos/{egreso_id}")
def anular_egreso(egreso_id: int, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    e = db.get(models.Egreso, egreso_id)
    if not e or not _ve_el_egreso(user, e): raise HTTPException(404, "Egreso no existe")
    if not _puede_modificar(user, e.fecha):
        raise HTTPException(403, "Solo el dueño puede anular egresos de otros días")
    if (motivo := _es_de_una_sesion(db, e)): raise HTTPException(409, motivo)
    db.delete(e); db.commit(); return {"ok": True}

# ---------- caja (solo dueño) ----------
def plata_que_entro(db, ini, fin):
    """Todo lo que entró en el período: los abonos más las señas cobradas.

    Los abonos con `sena_id` NO cuentan: esa plata entró el día que se cobró la
    seña. En una sola función para que la caja, los reportes, el Excel y los
    gráficos no puedan contestar distinto.
    """
    # Un cobro anulado no entró: la fila sigue para poder explicar el día, pero
    # la plata no cuenta. Va acá y no en cada pantalla porque esta función es la
    # única que leen la caja, los reportes, el Excel y los gráficos.
    q_p = db.query(models.Pago).filter(models.Pago.sena_id.is_(None), _pago_cuenta())
    if ini and fin:
        q_p = q_p.filter(models.Pago.fecha >= ini, models.Pago.fecha < fin)
    pagos = q_p.all()
    q = db.query(models.Sena).filter(_no_privado(models.Sena.anulada))
    if ini: q = q.filter(models.Sena.fecha >= ini)
    if fin: q = q.filter(models.Sena.fecha < fin)
    return pagos, q.all()

def plata_anulada(db, ini, fin):
    """Los cobros y señas anulados que caen en el período, para poder mostrarlos.

    Por la fecha ORIGINAL y no por la de la anulación: la plata entró ese día y
    ese día es el que tiene que poder explicar por qué ya no está. Si se contara
    el día en que se anuló, la caja de hoy mostraría un descuento de una venta
    de la semana pasada y ninguno de los dos días cerraría solo.
    """
    q_p = db.query(models.Pago).filter(models.Pago.sena_id.is_(None),
                                       models.Pago.anulado == True)
    q_s = db.query(models.Sena).filter(models.Sena.anulada == True)
    if ini:
        q_p = q_p.filter(models.Pago.fecha >= ini)
        q_s = q_s.filter(models.Sena.fecha >= ini)
    if fin:
        q_p = q_p.filter(models.Pago.fecha < fin)
        q_s = q_s.filter(models.Sena.fecha < fin)
    return q_p.all(), q_s.all()

def _sv(db, i, f):
    pagos, senas = plata_que_entro(db, i, f)
    return sum(p.monto for p in pagos) + sum(s.monto for s in senas)
def _se(db, i, f): return sum((e.monto or 0) for e in db.query(models.Egreso).filter(models.Egreso.fecha >= i, models.Egreso.fecha < f))

def num_comprobante(comp) -> str:
    """"N-00016" o "P-00016". Gemelo de numComp() en escpos.js: con otro prefijo,
    el mismo ticket es A- en Caja y N- en el Historial y no se lo puede cruzar."""
    return f'{"N" if comp.tipo == "ticket" else "P"}-{comp.numero:05d}'

def _pago_detalle(p):
    """Detalle de un cobro para la caja: hora, monto, forma de pago y a qué comprobante pertenece."""
    comp = p.comprobante
    ref = "—"
    if comp:
        ref = num_comprobante(comp)
        if comp.cliente_nombre:
            ref += f" · {comp.cliente_nombre}"
    return {"id": p.id, "hora": hora_argentina(p.fecha).strftime("%H:%M"), "total": p.monto,
            "forma_pago": p.forma_pago, "alias": p.alias, "ref": ref,
            "comprobante_id": comp.id if comp else None,
            # Un cobro de otro día salda una deuda: la venta no se anula desde ese cobro.
            "del_servicio": bool(comp and comp.tipo == "ticket" and
                                 hora_argentina(p.fecha).date() == hora_argentina(comp.fecha).date())}


# ---------- señas ----------

def lista_de_sena(sena) -> str:
    """Con qué lista se mide una seña. La de efectivo cobrada con el 10% menos
    vale como efectivo; cualquier otra, a la par de la de transferencia."""
    return "Efectivo" if sena.forma_pago == "Efectivo" and sena.con_descuento else "Transferencia"

def valor_en_transferencia(plata: int, sena) -> int:
    """Lo que vale plata de una seña en la lista de transferencia. La de efectivo
    vale entera lo que valdría un producto de ese precio (`calcular_transfer`), y
    una parte suya, su proporción: redondear cada parte regalaría el redondeo dos veces."""
    if lista_de_sena(sena) != "Efectivo" or not sena.monto: return plata
    total = calcular_transfer(sena.monto)
    return (plata * total + sena.monto // 2) // sena.monto

def valor_en_efectivo(plata: int, forma: str | None) -> int:
    """Lo que vale plata de una seña contra una cuenta en la lista de efectivo."""
    return plata if forma == "Efectivo" else (plata * 9 + 5) // 10

def usado_de_senas(db, ids) -> dict:
    """{id de seña: plata ya usada}, de sus abonos. La seña guarda lo que entró y
    no se parte: lo que le queda libre es la resta."""
    if not ids: return {}
    return dict(db.query(models.Pago.sena_id, func.sum(models.Pago.monto))
                  .filter(models.Pago.sena_id.in_(list(ids)), _pago_cuenta())
                  .group_by(models.Pago.sena_id).all())

def senas_en_anulados(db, ids) -> dict:
    """{id de seña: ["N-00012", ...]}: los tickets donde estuvo aplicada y se anularon.

    Sale de sus abonos anulados, que quedan en la base: sin esto la seña volvía
    a "a favor" sin decir que había pasado por un ticket.
    """
    if not ids: return {}
    filas = (db.query(models.Pago.sena_id, models.Comprobante)
               .join(models.Comprobante, models.Comprobante.id == models.Pago.comprobante_id)
               .filter(models.Pago.sena_id.in_(list(ids)), models.Pago.anulado == True,
                       models.Comprobante.activo == False)
               .order_by(models.Pago.fecha).all())
    out = {}
    for sena_id, comp in filas:
        num = num_comprobante(comp)
        if num not in out.setdefault(sena_id, []): out[sena_id].append(num)
    return out

def _sena_json(s, nombre=None, usado: int = 0, estuvo_en: list | None = None):
    libre = 0 if s.anulada else max(s.monto - usado, 0)
    return {"id": s.id, "numero": s.numero, "cliente_id": s.cliente_id, "cliente": nombre,
            "fecha": hora_argentina(s.fecha).strftime("%d/%m/%Y"),
            "hora": hora_argentina(s.fecha).strftime("%H:%M"),
            "monto": s.monto, "forma_pago": s.forma_pago, "alias": s.alias,
            "negocio": s.negocio or "depi", "con_descuento": bool(s.con_descuento),
            "notas": s.notas, "usada": s.comprobante_id is not None,
            "comprobante_id": s.comprobante_id,
            # El número del ticket, no su id: el id no está escrito en ningún papel.
            "comprobante_numero": (s.comprobante.numero if s.comprobante_id and s.comprobante else None),
            "anulada": bool(s.anulada),
            "usuario": s.usuario,
            # Lo que se le dijo al tomarla, lo que ya se usó y lo que le queda:
            # las pantallas y el papel muestran estos, sin hacer la cuenta.
            "valor_total": valor_en_transferencia(s.monto, s),
            "usado": usado, "libre": libre,
            "valor": valor_en_transferencia(libre, s),
            "valor_efectivo": valor_en_efectivo(libre, lista_de_sena(s)),
            "parcial": bool(usado) and libre > 0,
            "estuvo_en": estuvo_en or []}

def senas_libres(db, cliente_id: int, negocio: str):
    """Las que todavía no se usaron, de ese negocio. Se aplican todas juntas: si
    señó dos turnos, las dos son plata suya y elegir cuál no tiene sentido."""
    return (db.query(models.Sena)
              .filter(models.Sena.cliente_id == cliente_id,
                      _negocio_sena() == negocio,
                      models.Sena.comprobante_id.is_(None),
                      _no_privado(models.Sena.anulada))
              .order_by(models.Sena.fecha).all())

def _negocio_sena():
    # Un backup viejo restaurado la trae en NULL hasta el próximo migrar(): es de depilación.
    return func.coalesce(models.Sena.negocio, "depi")

def negocio_de(comp) -> str:
    return "depi" if comp.depilacion else "pelu"

@app.post("/api/senas")
def crear_sena(datos: SenaIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Plata adelantada de una clienta. Entra a la caja de HOY."""
    cli = db.get(models.Cliente, datos.cliente_id)
    if not cli: raise HTTPException(404, "Ese cliente no existe")
    forma = forma_de_pago(db, datos.forma_pago or "Efectivo")
    monto = datos.monto if datos.valor is None else datos.valor
    if not monto or monto <= 0: raise HTTPException(400, "El monto tiene que ser positivo")
    if datos.negocio not in ("pelu", "depi"):
        raise HTTPException(400, "Decí si la seña es de peluquería o de depilación")
    # En peluquería la seña en efectivo lleva el 10%, como todo lo que se paga en
    # efectivo: vale en transferencia el 10% más de lo que entra. En depilación, a la par.
    con_descuento = datos.negocio == "pelu" and forma == "Efectivo"
    if con_descuento and datos.valor is not None: monto = (datos.valor * 9 + 5) // 10
    s = models.Sena(numero=siguiente_numero_sena(db), cliente_id=cli.id, monto=monto,
                    forma_pago=forma, negocio=datos.negocio, con_descuento=con_descuento,
                    alias=(datos.alias or "").strip() or None,
                    notas=(datos.notas or "").strip() or None,
                    usuario=user.get("usuario", "?"))
    db.add(s); db.commit(); db.refresh(s)
    return _sena_json(s, cli.nombre)

@app.get("/api/senas")
def listar_senas(cliente_id: int | None = None, solo_libres: bool = False, de: str | None = None,
                 _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    q = db.query(models.Sena, models.Cliente.nombre).join(
        models.Cliente, models.Cliente.id == models.Sena.cliente_id)
    if cliente_id: q = q.filter(models.Sena.cliente_id == cliente_id)
    if de: q = q.filter(_negocio_sena() == de)
    if solo_libres:
        q = q.filter(models.Sena.comprobante_id.is_(None), _no_privado(models.Sena.anulada))
    filas = q.order_by(models.Sena.fecha.desc()).limit(300).all()
    ids = [s.id for s, _n in filas]
    usado, estuvo = usado_de_senas(db, ids), senas_en_anulados(db, ids)
    return [_sena_json(s, n, usado.get(s.id) or 0, estuvo.get(s.id)) for s, n in filas]

@app.get("/api/senas/{sena_id}")
def ver_sena(sena_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    s = db.get(models.Sena, sena_id)
    if not s: raise HTTPException(404, "Esa seña no existe")
    return _sena_json(s, s.cliente.nombre if s.cliente else None, usado_de_senas(db, [s.id]).get(s.id) or 0,
                      senas_en_anulados(db, [s.id]).get(s.id))

@app.delete("/api/senas/{sena_id}")
def anular_sena(sena_id: int, motivo: str = "", user = Depends(usuario_actual),
                db: Session = Depends(get_db)):
    """Se devolvió la plata. Una seña ya usada no se anula: se anula el comprobante.

    Queda anulada y no borrada, así que el número sigue estando y la devolución
    se ve. Con motivo, igual que un cobro: es plata que entró y que sale.
    """
    s = db.get(models.Sena, sena_id)
    if not s: raise HTTPException(404, "Esa seña no existe")
    if s.anulada: raise HTTPException(409, "Esa seña ya estaba anulada")
    # Una seña libre no cuelga de ningún comprobante, así que acá no hay sesión
    # de depilación de la cual colgarse: para el empleado es el día y nada más.
    exigir_poder_anular(db, user, s.fecha)
    m = exigir_motivo(motivo)
    if s.comprobante_id:
        raise HTTPException(400, "Esa seña ya se usó en un comprobante. Anulá el comprobante.")
    if usado_de_senas(db, [s.id]).get(s.id):
        raise HTTPException(400, "De esa seña ya se usó una parte: lo que queda se usa en la próxima jornada")
    s.anulada = True
    s.anulado_por = user.get("usuario")
    s.anulado_motivo = m
    s.anulado_en = fecha_hora_now_utc().replace(tzinfo=None)
    db.commit(); return {"ok": True}

@app.delete("/api/senas/{sena_id}/definitivo")
def borrar_sena(sena_id: int, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Borra de verdad una seña YA anulada. Solo la dueña.

    Misma regla que un cobro: anular primero deja el motivo escrito en la fila,
    que es el único lugar donde queda.
    """
    s = db.get(models.Sena, sena_id)
    if not s: raise HTTPException(404, "Esa seña no existe")
    if not s.anulada:
        raise HTTPException(409, "Primero hay que anularla con un motivo; después se borra")
    db.delete(s); db.commit(); return {"ok": True}

def sena_saldado(sena, comp, saldo: int, libre: int | None = None) -> tuple[int, int]:
    """De una seña: cuánta se usa y cuánto de la cuenta salda.

    El 10% es de la plata que entra en EFECTIVO, no del trabajo, así que lo que
    tapa sale de en qué lista está escrita cada cosa: efectivo contra cuenta en
    transferencia tapa lo de `valor_en_transferencia`; transferencia contra efectivo, monto × 0,9.
    """
    libre = sena.monto if libre is None else libre
    forma = lista_de_sena(sena)
    en_efectivo = forma == "Efectivo"
    cuenta_en_efectivo = comp.forma_pago == "efectivo"
    if en_efectivo == cuenta_en_efectivo:
        bruto, plata_de = libre, (lambda tapa: tapa)
    elif en_efectivo:
        total = calcular_transfer(sena.monto)
        bruto, plata_de = valor_en_transferencia(libre, sena), (lambda tapa: -(-tapa * sena.monto // total))
    else:
        bruto, plata_de = valor_en_efectivo(libre, forma), (lambda tapa: (tapa * 20 + 9) // 18)
    if bruto <= saldo:
        return libre, bruto
    return min(libre, plata_de(saldo)), saldo

def _aplicar_senas(db, comp) -> tuple[int, int]:
    """Usa las señas libres del cliente como abono. No hace commit.

    Solo las del negocio del ticket: una de depilación puesta en un corte le gasta
    a la clienta la plata de la jornada que viene, y al revés.
    """
    aplicadas, total = 0, 0
    libres = senas_libres(db, comp.cliente_id, negocio_de(comp))
    usado = usado_de_senas(db, [s.id for s in libres])
    for s in libres:
        saldo = estado_comprobante(db, comp)["saldo"]
        if saldo <= 0: break
        libre = s.monto - (usado.get(s.id) or 0)
        if libre <= 0: continue
        usa, saldado = sena_saldado(s, comp, saldo, libre)
        db.add(models.Pago(comprobante_id=comp.id, monto=usa, saldado=saldado,
                           forma_pago="Seña", desc_aplicado=saldado - usa, sena_id=s.id))
        db.flush()
        # Usada es usada entera: con algo libre sigue a favor, la misma seña.
        if usa >= libre: s.comprobante_id = comp.id
        aplicadas += 1; total += usa
    return aplicadas, total

@app.post("/api/comprobantes/{comp_id}/aplicar-senas")
def aplicar_senas(comp_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Usa las señas libres de la clienta como abono de este ticket.

    Cada seña deja su propio abono con `sena_id`, así se puede seguir cuál plata
    vino de dónde. El abono salda la cuenta pero no es plata del día: entró
    cuando se cobró la seña.
    """
    comp = _trabar_comprobante(db, comp_id)
    if not comp or not comp.activo: raise HTTPException(404, "Comprobante no existe")
    if comp.tipo != "ticket": raise HTTPException(400, "Solo se cobran tickets, no presupuestos")
    if not comp.cliente_id: raise HTTPException(400, "El comprobante no tiene cliente registrado")
    if not senas_libres(db, comp.cliente_id, negocio_de(comp)):
        raise HTTPException(400, "Esa clienta no tiene señas sin usar")
    aplicadas, total = _aplicar_senas(db, comp)
    db.commit()
    return {"ok": True, "aplicadas": aplicadas, "total": total,
            "saldo": estado_comprobante(db, comp)["saldo"]}

def egresos_para(db, user, q):
    """Los egresos de una consulta como los ve quien pregunta.

    Al empleado los privados le llegan juntos, uno por forma de pago y como
    "Sueldo", sin concepto ni número: la plata salió del cajón y su arqueo tiene
    que contarla, pero qué fue no es asunto suyo. Uno negativo (plata que vuelve)
    se junta aparte, que sumado a otro se taparían.
    """
    todos = q.all()
    if es_dueno(user): return todos
    propios = [e for e in todos if not e.privado]
    grupos = {}
    for e in todos:
        if e.privado and e.monto:
            grupos.setdefault((e.forma_pago, e.monto > 0), []).append(e)
    juntos = [SimpleNamespace(id=f"privado-{forma}-{int(pos)}", numero=None, tipo=TIPO_SUELDO_DEFECTO,
                              concepto=None, forma_pago=forma, monto=sum(e.monto for e in es),
                              fecha=max(e.fecha for e in es), privado=False, depilacion=False,
                              sesion_id=None, resumen=True)
              for (forma, pos), es in grupos.items()]
    return sorted(propios + juntos, key=lambda e: e.fecha)

@app.get("/api/caja/dia")
def caja_dia(fecha: str | None = None, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    d = date.fromisoformat(fecha) if fecha else hoy_argentina()
    # El empleado ve la caja de HOY y nada más. Lo de días anteriores es la
    # historia del local: cuánto se facturó la semana pasada no es asunto de
    # quien atiende, igual que los reportes. Y el arqueo que le sirve es el de
    # hoy, que es el que tiene que cuadrar con la plata que hay en el cajón.
    if not es_dueno(user) and d != hoy_argentina():
        raise HTTPException(403, "Solo se puede ver la caja de hoy")
    ini, fin = _rango_dia(d)
    pagos, senas = plata_que_entro(db, ini, fin)
    todos_eg = egresos_para(db, user, db.query(models.Egreso).filter(
        models.Egreso.fecha >= ini, models.Egreso.fecha < fin))
    # Un egreso de monto NEGATIVO es plata que VUELVE al cajón: el ajuste de una
    # sesión de depilación que al corregirla resultó pagada de más. Va del lado
    # de los movimientos y no del de los egresos, que es lo que es; listado como
    # un egreso en rojo se lee exactamente al revés de lo que pasó.
    egresos = [e for e in todos_eg if (e.monto or 0) >= 0]
    ajustes = [e for e in todos_eg if (e.monto or 0) < 0]
    ing = (sum(p.monto for p in pagos) + sum(s.monto for s in senas)
           + sum(-(e.monto or 0) for e in ajustes))
    egr = sum((e.monto or 0) for e in egresos)
    por_pago = {}; por_tipo = {}
    for p in pagos: por_pago[p.forma_pago] = por_pago.get(p.forma_pago, 0) + p.monto
    for s in senas: por_pago[s.forma_pago] = por_pago.get(s.forma_pago, 0) + s.monto
    for e in ajustes: por_pago[e.forma_pago] = por_pago.get(e.forma_pago, 0) - (e.monto or 0)
    for e in egresos: por_tipo[e.tipo] = por_tipo.get(e.tipo, 0) + (e.monto or 0)
    efectivo_ventas = (sum(p.monto for p in pagos if p.forma_pago == "Efectivo")
                       + sum(s.monto for s in senas if s.forma_pago == "Efectivo")
                       + sum(-(e.monto or 0) for e in ajustes if e.forma_pago == "Efectivo"))
    efectivo_egresos = sum((e.monto or 0) for e in egresos if e.forma_pago == "Efectivo")
    # Cuánto de lo que entró es depilación. La plata está en el cajón igual que
    # cualquier otra —la clienta paga en el mostrador— así que NO se saca de la
    # caja: sacarla dejaría el arqueo pidiendo menos efectivo del que hay. Se
    # marca, nada más, y el día de depilación se mira entero en su pantalla.
    ids_depi = {c for (c,) in db.query(models.Comprobante.id).filter(
        models.Comprobante.depilacion == True,
        models.Comprobante.id.in_([p.comprobante_id for p in pagos]))} if pagos else set()
    # Las señas son todas de depilación.
    ing_depi = sum(p.monto for p in pagos if p.comprobante_id in ids_depi) + sum(s.monto for s in senas)
    fondo = get_fondo_dia(db, d)
    # Lo anulado de ESTE día. No suma ni resta de ningún total: el arqueo pide la
    # plata que hay en el cajón y esa plata ya no está. Está para que el día se
    # pueda explicar, que es lo que antes no se podía.
    pg_anul, sn_anul = plata_anulada(db, ini, fin)
    anulaciones = sorted(
        [{"id": p.id, "hora": hora_argentina(p.fecha).strftime("%H:%M"), "ref": _pago_detalle(p)["ref"],
          "total": p.monto, "forma_pago": p.forma_pago,
          "por": p.anulado_por, "motivo": p.anulado_motivo,
          "cuando": hora_argentina(p.anulado_en).strftime("%d/%m %H:%M") if p.anulado_en else None}
         for p in pg_anul] +
        [{"id": s.id, "hora": hora_argentina(s.fecha).strftime("%H:%M"),
          "ref": f"Seña N-{(s.numero or 0):05d}" + (f" · {s.cliente.nombre}" if s.cliente else ""),
          "total": s.monto, "forma_pago": s.forma_pago, "es_sena": True,
          "por": s.anulado_por, "motivo": s.anulado_motivo,
          "cuando": hora_argentina(s.anulado_en).strftime("%d/%m %H:%M") if s.anulado_en else None}
         for s in sn_anul], key=lambda v: v["hora"])
    return {"fecha": d.isoformat(), "ingresos": ing, "egresos": egr, "neto": ing - egr,
            "anulaciones": anulaciones,
            "anulado_total": sum(a["total"] or 0 for a in anulaciones),
            "ventas": len(pagos) + len(senas) + len(ajustes) + len(egresos), "ingresos_por_pago": por_pago, "egresos_por_tipo": por_tipo,
            "ingresos_depilacion": ing_depi,
            "fondo": fondo, "efectivo_ventas": efectivo_ventas, "efectivo_egresos": efectivo_egresos,
            "efectivo_esperado": fondo + efectivo_ventas - efectivo_egresos,
            # Las señas van con la MISMA forma que un pago —`total` y `ref`—, que es
            # lo que la pantalla lee. Con nombres propios salían en $0 y sin
            # referencia, como si alguien hubiera cobrado nada.
            # Ordenado por hora: pagos, señas y ajustes se arman por separado y
            # concatenados dejaban una seña de las 17:20 abajo de un cobro de las 17:28.
            "ventas_detalle": sorted([{**_pago_detalle(p),
                                "depilacion": p.comprobante_id in ids_depi} for p in pagos] + [
                {"id": f"s{s.id}", "hora": hora_argentina(s.fecha).strftime("%H:%M"),
                 "ref": f"Seña N-{(s.numero or 0):05d}"
                        + (f" · {s.cliente.nombre}" if s.cliente else ""),
                 "total": s.monto, "forma_pago": s.forma_pago, "alias": s.alias,
                 "es_sena": True}
                for s in senas] + [
                {"id": f"a{e.id}", "hora": hora_argentina(e.fecha).strftime("%H:%M"),
                 "ref": e.concepto or "Ajuste", "total": -(e.monto or 0),
                 "forma_pago": e.forma_pago, "alias": None,
                 "es_ajuste": True, "privado": bool(e.privado)}
                for e in ajustes], key=lambda v: v["hora"]),
            "egresos_detalle": [{"id": e.id, "numero": e.numero,
                                 "hora": hora_argentina(e.fecha).strftime("%H:%M"), "tipo": e.tipo,
                                 "concepto": e.concepto, "monto": e.monto, "forma_pago": e.forma_pago,
                                 "privado": bool(e.privado), "depilacion": bool(e.depilacion),
                                 "resumen": bool(getattr(e, "resumen", False)),
                                 "no_se_toca": True if getattr(e, "resumen", False) else _es_de_una_sesion(db, e)}
                                for e in egresos]}

@app.get("/api/caja/diario")
def caja_diario(dias: int = 14, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    hoy = hoy_argentina(); out = []
    for i in range(dias):
        d = hoy - timedelta(days=i); ini, fin = _rango_dia(d)
        ing = _sv(db, ini, fin); egr = _se(db, ini, fin)
        out.append({"fecha": d.isoformat(), "ingresos": ing, "egresos": egr, "neto": ing - egr})
    return out

@app.get("/api/caja/semanal")
def caja_semanal(semanas: int = 8, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    hoy = hoy_argentina(); lunes = hoy - timedelta(days=hoy.weekday()); out = []
    for i in range(semanas):
        ini_d = lunes - timedelta(weeks=i)
        ini, _ = _rango_dia(ini_d); fin = ini + timedelta(days=7)
        ing = _sv(db, ini, fin); egr = _se(db, ini, fin)
        out.append({"semana_desde": ini_d.isoformat(), "ingresos": ing, "egresos": egr, "neto": ing - egr})
    return out

# ---------- inventario ----------
# Lo lee cualquiera: el empleado necesita saber si queda shampoo para venderlo, y
# preguntar por WhatsApp no es una forma de consultar el stock. Corregirlo sigue
# siendo de la dueña: el stock es plata y un número mal contado se arrastra.
@app.get("/api/inventario")
def inventario(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    prods = db.query(models.Item).filter(models.Item.es_producto == True, models.Item.activo == True).all()
    out = []
    for p in prods:
        sa = p.stock_actual or 0; sm = p.stock_minimo or 0
        out.append({"id": p.id, "nombre": p.nombre, "stock_actual": sa, "stock_minimo": sm,
                    "reponer": sa <= sm})
    return sorted(out, key=lambda x: x["nombre"])

@app.put("/api/inventario/{item_id}")
def set_stock(item_id: int, s: StockIn, user = Depends(solo_dueno), db: Session = Depends(get_db)):
    item = db.get(models.Item, item_id)
    if not item or not item.es_producto: raise HTTPException(404, "Producto no existe")
    viejo = item.stock_actual or 0
    nuevo = s.stock_actual
    if viejo != nuevo:
        log_stock(db, item, "manual", nuevo - viejo, f"Ajuste: {viejo} → {nuevo}", user.get("usuario","?"))
    item.stock_actual = nuevo; item.stock_minimo = s.stock_minimo
    db.commit(); return {"ok": True}

@app.post("/api/inventario/consumo")
def descontar_insumo(c: ConsumoIn, user = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Descuenta lo que se gastó en el local y no salió por una venta.

    Lo puede cargar el empleado, y el movimiento es "consumo" y no "manual":
    "usé 2 tinturas" y "conté mal, eran 8" son dos cosas distintas. Deja el
    stock en negativo a propósito: frenarlo en cero escondería el atraso.
    """
    item = db.get(models.Item, c.item_id)
    if not item or not item.es_producto: raise HTTPException(404, "Producto no existe")
    if c.cantidad < 1: raise HTTPException(400, "La cantidad tiene que ser al menos 1")
    if c.cantidad > 10_000: raise HTTPException(400, "Esa cantidad no parece real")
    motivo = (c.motivo or "").strip() or "Consumo del local"
    log_stock(db, item, "consumo", -c.cantidad, motivo, user.get("usuario", "?"))
    item.stock_actual = (item.stock_actual or 0) - c.cantidad
    db.commit()
    return {"ok": True, "nombre": item.nombre, "stock_actual": item.stock_actual}

@app.get("/api/inventario/historial")
def historial_stock(item_id: int | None = None, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    q = db.query(models.MovimientoStock).order_by(models.MovimientoStock.fecha.desc())
    if item_id:
        q = q.filter(models.MovimientoStock.item_id == item_id)
    movs = q.limit(200).all()
    return [{"id": m.id, "item_id": m.item_id, "fecha": m.fecha.isoformat(),
             "tipo": m.tipo, "antes": m.antes, "despues": m.despues,
             "cambio": m.cambio, "motivo": m.motivo, "usuario": m.usuario} for m in movs]

# ---------- reportes (solo dueño) ----------
def _ventana(dias: int, desde: str | None, hasta: str | None):
    # Si hay rango, lo usa. Si no, últimos `dias` CALENDARIO (hoy inclusive).
    # Si dias<=0, todo el historial.
    if desde or hasta:
        ini = datetime.fromisoformat(desde) if desde else None
        fin = (datetime.fromisoformat(hasta) + timedelta(days=1)) if hasta else None
        return ini, fin
    if dias and dias > 0:
        ini_hoy, fin_hoy = _rango_dia(hoy_argentina())
        return ini_hoy - timedelta(days=dias - 1), fin_hoy
    return None, None

def _filtrar(query, col, ini, fin):
    if ini is not None: query = query.filter(col >= ini)
    if fin is not None: query = query.filter(col < fin)
    return query

@app.get("/api/reportes/resumen")
def rep_resumen(dias: int = 30, desde: str | None = None, hasta: str | None = None,
                _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    ini, fin = _ventana(dias, desde, hasta)
    # Ingresos = plata que entró (igual que caja)
    pagos, senas = plata_que_entro(db, ini, fin)
    egresos = _filtrar(db.query(models.Egreso), models.Egreso.fecha, ini, fin).all()
    # El egreso en negativo es plata que volvió al cajón: cuenta de ingreso, como
    # en la caja y en el registro. Con el neto solo alcanzaba, pero el renglón de
    # egresos decía menos de lo que salió.
    vuelta = [e for e in egresos if (e.monto or 0) < 0]
    egresos = [e for e in egresos if (e.monto or 0) >= 0]
    ing = (sum(p.monto for p in pagos) + sum(s.monto for s in senas)
           + sum(-(e.monto or 0) for e in vuelta))
    egr = sum((e.monto or 0) for e in egresos)
    # desglose por forma de pago (mismo formato que /api/caja/dia)
    por_pago = {}
    for p in pagos:
        por_pago[p.forma_pago] = por_pago.get(p.forma_pago, 0) + p.monto
    for x in senas:
        por_pago[x.forma_pago] = por_pago.get(x.forma_pago, 0) + x.monto
    for e in vuelta:
        por_pago[e.forma_pago] = por_pago.get(e.forma_pago, 0) - (e.monto or 0)
    # Ventas = tickets emitidos (no presupuestos, no anulados)
    q = db.query(models.Comprobante).filter(
        models.Comprobante.tipo == "ticket",
        models.Comprobante.activo == True)
    n = _filtrar(q, models.Comprobante.fecha, ini, fin).count()
    # Lo anulado del período, aparte. Ya no está en `ingresos`: va como su propio
    # renglón para que un mes con muchas anulaciones se note en vez de leerse
    # como un mes flojo.
    pg_anul, sn_anul = plata_anulada(db, ini, fin)
    return {"ingresos": ing, "egresos": egr, "neto": ing - egr,
            "ventas": n, "ingresos_por_pago": por_pago,
            "anuladas": len(pg_anul) + len(sn_anul),
            "anulado": sum(p.monto for p in pg_anul) + sum(s.monto for s in sn_anul)}



@app.get("/api/reportes/deuda")
def rep_deuda(_ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Cuánto se debe HOY. No lleva período: es una foto, no un acumulado."""
    con_deuda = tickets_con_deuda(db)
    return {"deuda": sum(saldo for _, saldo in con_deuda), "tickets": len(con_deuda)}

def _movimientos(db, ini, fin):
    """Ingresos (pagos y señas) + egresos del período. Fuente ÚNICA para el registro y el Excel."""
    pagos, senas = plata_que_entro(db, ini, fin)
    egresos = _filtrar(db.query(models.Egreso), models.Egreso.fecha, ini, fin).all()
    movs = []
    for x in senas:
        movs.append({"fecha": x.fecha, "clase": "ingreso", "comprobante": "seña",
                     "cliente": (x.cliente.nombre if x.cliente else ""),
                     "detalle": "Seña" + (f" — {x.notas}" if x.notas else ""),
                     "forma_pago": x.forma_pago or "", "monto": x.monto})
    for p in pagos:
        comp = p.comprobante
        ref = "—"; cliente = ""; items = ""
        if comp:
            ref = num_comprobante(comp)
            cliente = comp.cliente_nombre or ""
            items = ", ".join(f"{l.cantidad}× {l.nombre}" for l in comp.lineas)
        movs.append({"fecha": p.fecha, "clase": "ingreso",
                     "comprobante": ref, "cliente": cliente, "detalle": items,
                     "forma_pago": (p.forma_pago or "") + (f" ({p.alias})" if p.alias else ""),
                     "monto": p.monto})
    for e in egresos:
        det = (e.tipo or "")
        if e.concepto: det += f" — {e.concepto}"
        # El correlativo va con "#" y no con "N-", que es el prefijo de los
        # tickets. En negativo es plata que volvió al cajón, así que entra como
        # ingreso y con el monto dado vuelta: listado como egreso negativo, la
        # columna se lee al revés y el Excel suma para el otro lado.
        vuelve = (e.monto or 0) < 0
        movs.append({"fecha": e.fecha, "clase": "ingreso" if vuelve else "egreso",
                     "comprobante": f"#{e.numero}" if e.numero else "",
                     "cliente": "", "detalle": det,
                     "forma_pago": e.forma_pago or "", "monto": abs(e.monto or 0)})
    movs.sort(key=lambda m: m["fecha"], reverse=True)
    return movs

@app.get("/api/reportes/excel")
def reportes_excel(dias: int = 30, desde: str | None = None, hasta: str | None = None,
                   _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    wb = Workbook()
    ws = wb.active
    ws.title = "Movimientos"

    # encabezados
    ws.append(["Fecha", "Hora", "Tipo", "Comprobante", "Cliente", "Detalle", "Forma de pago", "Monto"])

    # una sola fuente: la misma función que usa el registro de pantalla
    ini, fin = _ventana(dias, desde, hasta)
    for m in reversed(_movimientos(db, ini, fin)):
        signo = 1 if m["clase"] == "ingreso" else -1
        ws.append([hora_argentina(m["fecha"]).strftime("%d/%m/%Y"), hora_argentina(m["fecha"]).strftime("%H:%M"),
                   "Ingreso" if m["clase"] == "ingreso" else "Egreso",
                   m["comprobante"], m["cliente"], m["detalle"], m["forma_pago"],
                   signo * m["monto"]])

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=reportes.xlsx"})

# ---------- series temporales (para gráficos de línea) ----------
def _resolver_ventana(dias, desde, hasta, db):
    """Igual que _ventana, pero garantiza (ini, fin) concretos para bucketizar.

    Todo se maneja en UTC SIN zona: así lo devuelve _ventana y así lo guarda
    SQLite. fecha_hora_now_utc() sí trae zona, y mezclarlas reventaba el caso
    "Todo" con "can't compare offset-naive and offset-aware datetimes".
    """
    ahora = fecha_hora_now_utc().replace(tzinfo=None)
    ini, fin = _ventana(dias, desde, hasta)
    if ini is None:   # caso "Todo": arranca en el primer ticket
        primera = (db.query(models.Comprobante)
                     .filter(models.Comprobante.tipo == "ticket",
                             models.Comprobante.activo == True)
                     .order_by(models.Comprobante.fecha.asc()).first())
        ini = primera.fecha if primera else ahora - timedelta(days=30)
    if ini.tzinfo is not None: ini = ini.replace(tzinfo=None)
    if fin is None:
        fin = ahora + timedelta(days=1)
    if fin.tzinfo is not None: fin = fin.replace(tzinfo=None)
    if fin <= ini:
        fin = ini + timedelta(days=1)
    return ini, fin

def _buckets(ini, fin):
    """Lista de (inicio, fin_excl, etiqueta) y la granularidad elegida por el span.

    Los cortes van a la medianoche ARGENTINA, el mismo que usa _rango_dia(): con
    el corte en la medianoche UTC —las 21:00 del local— lo facturado de noche cae
    en la barra del día siguiente mientras la caja lo cuenta hoy.
    """
    span = (fin - ini).days
    corte = lambda f: datetime(f.year, f.month, f.day) + timedelta(hours=HORAS_ARG)
    arranque = hora_argentina(ini).date()
    out = []
    if span <= 31:
        gran = "dia"; d = corte(arranque)
        while d < fin:
            nd = d + timedelta(days=1); out.append((d, nd, d.strftime("%d/%m"))); d = nd
    elif span <= 130:
        gran = "semana"; d = corte(arranque - timedelta(days=arranque.weekday()))
        while d < fin:
            nd = d + timedelta(days=7); out.append((d, nd, d.strftime("%d/%m"))); d = nd
    else:
        gran = "mes"; d = corte(arranque.replace(day=1))
        while d < fin:
            sig = date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)
            nd = corte(sig)
            out.append((d, nd, d.strftime("%m/%Y"))); d = nd
    if not out:
        out = [(ini, fin, ini.strftime("%d/%m"))]; gran = "dia"
    return out, gran

def _serie(filas, etiqueta_de, limite, buckets):
    """filas: lista de (linea, fecha, clave). Arma top N por métrica y su serie por bucket."""
    starts = [b[0] for b in buckets]
    val = (lambda l: (l.cantidad or 0)) 
    totales = {}
    for l, f, clave in filas:
        totales[clave] = totales.get(clave, 0) + val(l)
    lim = max(1, min(int(limite or 3), 15))
    top = sorted(totales, key=lambda k: totales[k], reverse=True)[:lim]
    topset = set(top)
    series = {n: [0] * len(buckets) for n in top}
    for l, f, clave in filas:
        if clave not in topset:
            continue
        i = bisect.bisect_right(starts, f) - 1
        if i < 0 or i >= len(buckets) or f >= buckets[i][1]:
            continue
        series[clave][i] += val(l)
    return [{"nombre": n, "valores": series[n], "total": totales[n]} for n in top]

@app.get("/api/reportes/serie-items")
def serie_items(dias: int = 30, limite: int = 3, 
                desde: str | None = None, hasta: str | None = None,
                _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    ini, fin = _resolver_ventana(dias, desde, hasta, db)
    buckets, gran = _buckets(ini, fin)
    q = (db.query(models.ComprobanteLinea, models.Comprobante.fecha)
           .join(models.Comprobante)
           .filter(models.Comprobante.tipo == "ticket",
                   models.Comprobante.activo == True,
                   models.Comprobante.fecha >= ini, models.Comprobante.fecha < fin))
    filas = [(l, f, l.nombre) for l, f in q.all()]
    return {"buckets": [b[2] for b in buckets], "granularidad": gran,
            "series": _serie(filas, None, limite, buckets)}

@app.get("/api/reportes/serie-categorias")
def serie_categorias(dias: int = 30, limite: int = 3,
                     desde: str | None = None, hasta: str | None = None,
                     _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    ini, fin = _resolver_ventana(dias, desde, hasta, db)
    buckets, gran = _buckets(ini, fin)
    q = (db.query(models.ComprobanteLinea, models.Comprobante.fecha, models.Item.categoria)
           .join(models.Comprobante)
           .outerjoin(models.Item, models.ComprobanteLinea.item_id == models.Item.id)
           .filter(models.Comprobante.tipo == "ticket",
                   models.Comprobante.activo == True,
                   models.Comprobante.fecha >= ini, models.Comprobante.fecha < fin))
    filas = [(l, f, cat or "Otros") for l, f, cat in q.all()]
    return {"buckets": [b[2] for b in buckets], "granularidad": gran,
            "series": _serie(filas, None, limite, buckets)}

@app.get("/api/reportes/serie-caja")
def serie_caja(dias: int = 30, desde: str | None = None, hasta: str | None = None,
               _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Ingresos y egresos período a período, para ver la evolución del negocio."""
    ini, fin = _resolver_ventana(dias, desde, hasta, db)
    buckets, gran = _buckets(ini, fin)

    pagos, senas = plata_que_entro(db, ini, fin)
    pagos = pagos + senas          # para el gráfico, una seña es plata como cualquier otra
    egresos = _filtrar(db.query(models.Egreso), models.Egreso.fecha, ini, fin).all()

    def acumular(registros, monto_de):
        serie = [0] * len(buckets)
        for r in registros:
            for i, (b_ini, b_fin, _et) in enumerate(buckets):
                if b_ini <= r.fecha < b_fin:
                    serie[i] += monto_de(r) or 0
                    break
        return serie

    # Lo mismo que en el resumen: un egreso negativo es plata que entró.
    vuelta   = [e for e in egresos if (e.monto or 0) < 0]
    egresos  = [e for e in egresos if (e.monto or 0) >= 0]
    ingresos = acumular(pagos, lambda p: p.monto)
    for i, v in enumerate(acumular(vuelta, lambda e: -(e.monto or 0))): ingresos[i] += v
    egr      = acumular(egresos, lambda e: e.monto)
    return {"buckets": [b[2] for b in buckets], "granularidad": gran,
            "series": [{"nombre": "Ingresos", "valores": ingresos},
                       {"nombre": "Egresos",  "valores": egr}]}

@app.get("/api/reportes/ranking-items")
def ranking_items(dias: int = 30, limite: int = 8,
                  desde: str | None = None, hasta: str | None = None,
                  vista: str = "items",
                  _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Lo más vendido del período, por facturación y por cantidad.
    Lee de comprobantes (top-items mira la tabla vieja de ventas)."""
    ini, fin = _resolver_ventana(dias, desde, hasta, db)
    q = (db.query(models.ComprobanteLinea, models.Item.categoria)
           .join(models.Comprobante)
           .outerjoin(models.Item, models.ComprobanteLinea.item_id == models.Item.id)
           .filter(models.Comprobante.tipo == "ticket",
                   models.Comprobante.activo == True,
                   models.Comprobante.fecha >= ini, models.Comprobante.fecha < fin))
    agg = {}
    for linea, categoria in q.all():
        clave = (categoria or "Otros") if vista == "categorias" else (linea.nombre or "—")
        a = agg.setdefault(clave, {"nombre": clave, "cantidad": 0, "total": 0})
        a["cantidad"] += linea.cantidad or 0
        a["total"]    += linea.subtotal or 0
    ordenado = sorted(agg.values(), key=lambda x: x["total"], reverse=True)
    return {"filas": ordenado[:limite], "total_general": sum(a["total"] for a in agg.values())}


@app.get("/api/registro")
def registro_movimientos(desde: str | None = None, hasta: str | None = None,
                         dias: int = 0,
                         _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    ini, fin = _ventana(dias, desde, hasta)
    return [{"fecha": hora_argentina(m["fecha"]).strftime("%d/%m/%Y"), "hora": hora_argentina(m["fecha"]).strftime("%H:%M"),
             "clase": m["clase"], "comprobante": m["comprobante"], "cliente": m["cliente"],
             "detalle": m["detalle"], "forma_pago": m["forma_pago"], "monto": m["monto"]}
            for m in _movimientos(db, ini, fin)[:1000]]

# ---------- horarios del personal ----------
# Dos capas que no se mezclan: la DISPONIBILIDAD dice cuándo está cada una y la
# OCUPACIÓN —los turnos— qué está haciendo. Sin eso, un hueco a las 15:00 puede
# querer decir "está libre" o "hoy no vino".

def _hhmm_ok(t: str) -> bool:
    try:
        h, m = t.split(":")
        return len(t) == 5 and 0 <= int(h) <= 23 and 0 <= int(m) <= 59
    except Exception:
        return False

def _valida_tramo(desde: str, hasta: str):
    if not _hhmm_ok(desde) or not _hhmm_ok(hasta):
        raise HTTPException(400, "La hora va como HH:MM")
    if desde >= hasta:
        raise HTTPException(400, f"El tramo {desde}–{hasta} termina antes de empezar")

def disponibilidad(db, empleado_id: int, fecha: str) -> dict:
    """Cuándo está esta persona ese día.

    Si hay excepciones para esa fecha mandan ellas; si no, el horario fijo de ese
    día de la semana. Una excepción sin horas es "no viene" —cero tramos con
    `excepcion` puesto—, para que la pantalla diga por qué está vacío.
    """
    exc = (db.query(models.ExcepcionHorario)
             .filter(models.ExcepcionHorario.empleado_id == empleado_id,
                     models.ExcepcionHorario.fecha == fecha)
             .order_by(models.ExcepcionHorario.desde).all())
    if exc:
        tramos = [{"desde": e.desde, "hasta": e.hasta} for e in exc if e.desde and e.hasta]
        return {"tramos": tramos, "excepcion": True,
                "a_cargo": next((e.a_cargo for e in exc if e.a_cargo), None),
                "motivo": next((e.motivo for e in exc if e.motivo), None),
                "excepcion_ids": [e.id for e in exc]}
    dow = date.fromisoformat(fecha).weekday()
    fijos = (db.query(models.HorarioEmpleado)
               .filter(models.HorarioEmpleado.empleado_id == empleado_id,
                       models.HorarioEmpleado.dia_semana == dow)
               .order_by(models.HorarioEmpleado.desde).all())
    return {"tramos": [{"desde": h.desde, "hasta": h.hasta} for h in fijos],
            "excepcion": False, "motivo": None, "a_cargo": None, "excepcion_ids": []}

@app.get("/api/horarios")
def listar_horarios(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """El horario fijo de todos. Lo lee cualquiera: saber a qué hora entra cada
    una no es un dato reservado, y la agenda lo necesita para dibujar."""
    filas = db.query(models.HorarioEmpleado).order_by(models.HorarioEmpleado.dia_semana,
                                                      models.HorarioEmpleado.desde).all()
    out = {}
    for f in filas:
        out.setdefault(str(f.empleado_id), []).append(
            {"id": f.id, "dia_semana": f.dia_semana, "desde": f.desde, "hasta": f.hasta})
    return out

@app.put("/api/horarios/{emp_id}")
def guardar_horario(emp_id: int, datos: HorarioIn, _ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Reemplaza la semana entera de esa persona.

    Se manda completa y se pisa todo: de a un tramo, un error en el medio deja la
    semana partida y nadie sabe cuál mitad vale.
    """
    _empleado_o_404(db, emp_id)
    for t in datos.tramos:
        if not 0 <= t.dia_semana <= 6: raise HTTPException(400, "Día de la semana inválido")
        _valida_tramo(t.desde, t.hasta)
    # Dos tramos del mismo día que se pisan serían dos veces la misma hora
    # disponible, y la grilla la dibujaría dos veces encima de sí misma.
    por_dia = {}
    for t in datos.tramos: por_dia.setdefault(t.dia_semana, []).append(t)
    for _, ts in por_dia.items():
        ts.sort(key=lambda x: x.desde)
        for a, b in zip(ts, ts[1:]):
            if b.desde < a.hasta:
                raise HTTPException(400, f"Dos tramos del mismo día se pisan: {a.desde}–{a.hasta} y {b.desde}–{b.hasta}")
    db.query(models.HorarioEmpleado).filter(models.HorarioEmpleado.empleado_id == emp_id).delete()
    for t in datos.tramos:
        db.add(models.HorarioEmpleado(empleado_id=emp_id, dia_semana=t.dia_semana,
                                      desde=t.desde, hasta=t.hasta))
    db.commit(); return {"ok": True, "tramos": len(datos.tramos)}

@app.post("/api/excepciones")
def crear_excepcion(datos: ExcepcionIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """El horario de un día puntual, que le gana al fijo.

    Lo carga cualquiera: la que se cambió el turno con otra es la que sabe.
    """
    _empleado_o_404(db, datos.empleado_id)
    try:
        uno = date.fromisoformat(datos.fecha)
        otro = date.fromisoformat(datos.hasta_fecha) if datos.hasta_fecha else uno
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    if otro < uno: raise HTTPException(400, "El último día va después del primero")
    if (otro - uno).days > 180: raise HTTPException(400, "No se pueden cargar más de 180 días de una")
    tramos = []
    for d, h in ((datos.desde, datos.hasta), (datos.desde2, datos.hasta2)):
        if d or h:
            if not (d and h):
                raise HTTPException(400, "Poné las dos horas, o ninguna si ese día no viene")
            _valida_tramo(d, h)
            tramos.append((d, h))
    # Dos tramos que se pisan serían dos veces la misma hora disponible, y la
    # grilla los dibujaría uno encima del otro. Mismo criterio que el horario fijo.
    tramos.sort()
    if len(tramos) == 2 and tramos[1][0] < tramos[0][1]:
        raise HTTPException(400, "Los dos tramos se pisan")
    # Sin tramos es "no viene": una fila con las horas en NULL, que es un dato y
    # no un agujero. La grilla tiene que poder distinguirlo de "nadie cargó nada".
    motivo = (datos.motivo or "").strip() or None
    dias = [uno + timedelta(days=i) for i in range((otro - uno).days + 1)]
    for f in dias:
        iso = f.isoformat()
        db.query(models.ExcepcionHorario).filter(
            models.ExcepcionHorario.empleado_id == datos.empleado_id,
            models.ExcepcionHorario.fecha == iso).delete()
        for d, h in (tramos or [(None, None)]):
            db.add(models.ExcepcionHorario(empleado_id=datos.empleado_id, fecha=iso,
                                           desde=d, hasta=h, motivo=motivo))
    db.commit(); return {"ok": True}

@app.delete("/api/excepciones/{emp_id}/{fecha}")
def borrar_excepcion(emp_id: int, fecha: str, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Saca la excepción y ese día vuelve al horario fijo."""
    n = db.query(models.ExcepcionHorario).filter(
        models.ExcepcionHorario.empleado_id == emp_id,
        models.ExcepcionHorario.fecha == fecha).delete()
    db.commit(); return {"ok": True, "borradas": n}

@app.post("/api/agenda/abrir-dia")
def abrir_dia(datos: AbrirDiaIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """Abre una fecha suelta con el mismo horario para varias: el día de depilación.

    Deja la fecha EXACTA como se manda: a las que no vienen en la lista se les
    saca la excepción, así que destildar a alguien y guardar la deja afuera. No
    es una regla del calendario a propósito.
    """
    try:
        date.fromisoformat(datos.fecha)
    except ValueError:
        raise HTTPException(400, "Fecha inválida")
    _valida_tramo(datos.desde, datos.hasta)
    ids = set(datos.empleados)
    for eid in ids: _empleado_o_404(db, eid)

    activos = [e.id for e in db.query(models.Empleado).filter(models.Empleado.activo == True)]
    db.query(models.ExcepcionHorario).filter(
        models.ExcepcionHorario.fecha == datos.fecha,
        models.ExcepcionHorario.empleado_id.in_([e for e in activos if e not in ids])).delete(
            synchronize_session=False)
    for eid in ids:
        db.query(models.ExcepcionHorario).filter(
            models.ExcepcionHorario.empleado_id == eid,
            models.ExcepcionHorario.fecha == datos.fecha).delete()
        db.add(models.ExcepcionHorario(empleado_id=eid, fecha=datos.fecha,
                                       desde=datos.desde, hasta=datos.hasta,
                                       motivo=(datos.motivo or "").strip() or None,
                                       a_cargo=(datos.a_cargo or "").strip() or None))
    db.commit()
    return {"ok": True, "empleados": len(ids)}

@app.get("/api/agenda/dia")
def agenda_dia(fecha: str | None = None, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    """El día armado para la grilla por columnas: quién está, cuándo y con qué.

    La ventana de horas sale del día y no de una constante: de lo más temprano
    que alguien entra a lo más tarde que alguien sale, estirada si hay un turno
    afuera de eso —uno a las 8 con todas entrando 9 tiene que verse—.
    """
    if not fecha: fecha = hoy_argentina().isoformat()
    try:
        date.fromisoformat(fecha)
    except ValueError:
        raise HTTPException(400, "Fecha inválida")

    empleados = (db.query(models.Empleado).filter(models.Empleado.activo == True)
                   .order_by(models.Empleado.nombre).all())
    turnos = (db.query(models.Turno)
                .filter(models.Turno.fecha == fecha, models.Turno.activo == True)
                .order_by(models.Turno.hora).all())

    filas, horas = [], []
    for e in empleados:
        d = disponibilidad(db, e.id, fecha)
        filas.append({"id": e.id, "nombre": e.nombre, "tramos": d["tramos"],
                      "excepcion": d["excepcion"], "motivo": d["motivo"],
                      "a_cargo": d.get("a_cargo")})
        for t in d["tramos"]: horas += [t["desde"], t["hasta"]]

    def fin_de(t):
        h, m = (int(x) for x in t.hora.split(":"))
        total = h * 60 + m + (t.duracion_min or 30)
        return f"{min(total // 60, 23):02d}:{total % 60:02d}"

    salida_turnos = []
    for t in turnos:
        salida_turnos.append({"id": t.id, "hora": t.hora, "fin": fin_de(t),
                              "duracion_min": t.duracion_min or 30,
                              "cliente": t.cliente, "cliente_id": t.cliente_id,
                              "servicio": t.servicio, "peluquero": t.peluquero,
                              "notas": t.notas})
        horas += [t.hora, fin_de(t)]

    horas = [h for h in horas if _hhmm_ok(h)]
    # Redondeado a la hora para arriba y para abajo: una grilla que arranca 8:45
    # se lee peor que una que arranca a las 8, y no gana nada.
    apertura = (min(horas)[:2] + ":00") if horas else "08:00"
    cierre_crudo = max(horas) if horas else "20:00"
    cierre = cierre_crudo if cierre_crudo.endswith(":00") else f"{min(int(cierre_crudo[:2]) + 1, 23):02d}:00"
    if cierre <= apertura: cierre = f"{min(int(apertura[:2]) + 1, 23):02d}:00"

    # Si no hay NINGÚN horario cargado, todos los días salen vacíos y la pantalla
    # diría "este día no trabaja nadie", que manda a abrir esa fecha sola cuando
    # lo que falta es la semana entera.
    sin_horarios = db.query(models.HorarioEmpleado).first() is None

    return {"fecha": fecha, "apertura": apertura, "cierre": cierre,
            "sin_horarios": sin_horarios,
            "empleados": filas, "turnos": salida_turnos}

# ---------- agenda de turnos ----------

@app.post("/api/turnos")
def crear_turno(turno: TurnoIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    fecha = turno.fecha or hora_argentina(fecha_hora_now_utc()).strftime("%Y-%m-%d")
    if not _hhmm_ok(turno.hora): raise HTTPException(400, "La hora va como HH:MM")
    if not 5 <= turno.duracion_min <= 12 * 60:
        raise HTTPException(400, "La duración va de 5 minutos a 12 horas")
    nuevo = models.Turno(fecha=fecha, hora=turno.hora, cliente=turno.cliente, cliente_id=turno.cliente_id,
                         servicio=turno.servicio, peluquero=turno.peluquero, notas=turno.notas,
                         duracion_min=turno.duracion_min)
    db.add(nuevo)
    db.commit()
    db.refresh(nuevo)
    return {"id": nuevo.id, "ok": True}

@app.put("/api/turnos/{turno_id}")
def editar_turno(turno_id: int, datos: TurnoIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    turno = db.get(models.Turno, turno_id)
    if not turno:
        raise HTTPException(404, "Turno no encontrado")
    turno.hora = datos.hora
    turno.cliente_id = datos.cliente_id
    turno.cliente = datos.cliente
    turno.servicio = datos.servicio
    turno.peluquero = datos.peluquero
    turno.notas = datos.notas
    if not 5 <= datos.duracion_min <= 12 * 60:
        raise HTTPException(400, "La duración va de 5 minutos a 12 horas")
    turno.duracion_min = datos.duracion_min
    db.commit()
    return {"ok": True}

@app.delete("/api/turnos/{turno_id}")
def cancelar_turno(turno_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    turno = db.get(models.Turno, turno_id)
    if not turno:
        raise HTTPException(404, "Turno no encontrado")
    turno.activo = False
    db.commit()
    return {"ok": True}

@app.get("/api/turnos")
def listar_turnos(fecha: str | None = None, desde: str | None = None, hasta: str | None = None,
                  _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    q = db.query(models.Turno)
    if desde and hasta:
        q = q.filter(models.Turno.fecha >= desde, models.Turno.fecha <= hasta)
    else:
        if not fecha: fecha = hora_argentina(fecha_hora_now_utc()).strftime("%Y-%m-%d")
        q = q.filter(models.Turno.fecha == fecha)
    turnos = q.all()
    turnos.sort(key=lambda t: (t.fecha, t.hora))
    return [{"id": t.id, "fecha": t.fecha, "hora": t.hora, "cliente": t.cliente, "cliente_id": t.cliente_id,
             "servicio": t.servicio, "peluquero": t.peluquero, "notas": t.notas,
             "duracion_min": t.duracion_min or 30, "activo": t.activo} for t in turnos]

# ---------- notas diarias ----------

@app.post("/api/notas")
def crear_nota(nota: NotaIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    fecha = nota.fecha or hora_argentina(fecha_hora_now_utc()).strftime("%Y-%m-%d")
    nueva = models.NotaDiaria(fecha=fecha, texto=nota.texto)
    db.add(nueva); db.commit(); db.refresh(nueva)
    return {"id": nueva.id, "ok": True}

@app.get("/api/notas")
def listar_notas(fecha: str | None = None, desde: str | None = None, hasta: str | None = None,
                 _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    q = db.query(models.NotaDiaria).filter(models.NotaDiaria.activo == True)
    if desde and hasta: # Esto significa q si existen soalmente no, porque se puede usar la funcion sin que esten por los none? explicame eso de paso
      q = q.filter(models.NotaDiaria.fecha >= desde, models.NotaDiaria.fecha <= hasta)                                        
    elif fecha:
      q = q.filter(models.NotaDiaria.fecha == fecha)
    # si no viene nada, devuelve todo lo activo (lo usa el feed general)
    notas = q.all()
    notas.sort(key=lambda n: (n.fecha, n.creada), reverse=True)
    return [{"id": n.id, "fecha": n.fecha, "texto": n.texto,
             "creada": hora_argentina(n.creada).strftime("%d/%m/%Y %H:%M")}                        # n.creada → hora argentina y formateá (mirá ventas_registro)
            for n in notas]

@app.delete("/api/notas/{nota_id}")
def borrar_nota(nota_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    nota = db.get(models.NotaDiaria, nota_id)                                     # traela por id (mirá cancelar_turno)
    if not nota: raise HTTPException(404, "Nota no encontrada")
    nota.activo = False
    db.commit(); return {"ok": True}

# ---------- descuentos ----------
@app.get("/api/descuentos")
def listar_descuentos(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    return [{"id": d.id, "nombre": d.nombre, "porcentaje": d.porcentaje, "mostrar_motivo": d.mostrar_motivo}
            for d in db.query(models.Descuento).filter(models.Descuento.activo == True).order_by(models.Descuento.nombre)]

@app.post("/api/descuentos")
def crear_descuento(d: DescuentoIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    if d.porcentaje < 0 or d.porcentaje > 100: raise HTTPException(400, "Porcentaje inválido")
    nuevo = models.Descuento(nombre=d.nombre.strip(), porcentaje=d.porcentaje, mostrar_motivo=d.mostrar_motivo)
    db.add(nuevo); db.commit(); db.refresh(nuevo); return {"id": nuevo.id}

@app.put("/api/descuentos/{desc_id}")
def editar_descuento(desc_id: int, cambios: DescuentoEdit, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    d = db.get(models.Descuento, desc_id)
    if not d: raise HTTPException(404, "Descuento no existe")
    if cambios.nombre is not None: d.nombre = cambios.nombre.strip()
    if cambios.porcentaje is not None:
        if cambios.porcentaje < 0 or cambios.porcentaje > 100: raise HTTPException(400, "Porcentaje inválido")
        d.porcentaje = cambios.porcentaje
    if cambios.mostrar_motivo is not None: d.mostrar_motivo = cambios.mostrar_motivo
    if cambios.activo is not None: d.activo = cambios.activo
    db.commit(); return {"ok": True}

@app.delete("/api/descuentos/{desc_id}")
def borrar_descuento(desc_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    d = db.get(models.Descuento, desc_id)
    if not d: raise HTTPException(404, "Descuento no existe")
    d.activo = False; db.commit(); return {"ok": True}

# ---------- ajustes por ítem (descuento o recargo de UNA línea) ----------
@app.get("/api/ajustes-item")
def listar_ajustes_item(_ = Depends(usuario_actual), db: Session = Depends(get_db)):
    return [{"id": a.id, "nombre": a.nombre, "porcentaje": a.porcentaje, "monto": a.monto or 0}
            for a in db.query(models.AjusteItem).filter(models.AjusteItem.activo == True)
                       .order_by(models.AjusteItem.porcentaje, models.AjusteItem.nombre)]

@app.post("/api/ajustes-item")
def crear_ajuste_item(a: AjusteItemIn, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    # Un ajuste guardado es de un tipo o del otro, nunca de los dos: si fuera
    # "-10% y -$2000" nadie sabría en qué orden se aplican.
    if a.porcentaje and a.monto: raise HTTPException(400, "Poné porcentaje o monto, no los dos")
    if not a.porcentaje and not a.monto: raise HTTPException(400, "El ajuste no puede ser 0")
    if a.porcentaje < -100 or a.porcentaje > 100: raise HTTPException(400, "Porcentaje inválido (-100 a 100)")
    if not a.nombre.strip(): raise HTTPException(400, "Falta el nombre")
    nuevo = models.AjusteItem(nombre=a.nombre.strip(), porcentaje=a.porcentaje, monto=a.monto)
    db.add(nuevo); db.commit(); db.refresh(nuevo); return {"id": nuevo.id}

@app.put("/api/ajustes-item/{aj_id}")
def editar_ajuste_item(aj_id: int, cambios: AjusteItemEdit, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    a = db.get(models.AjusteItem, aj_id)
    if not a: raise HTTPException(404, "Ajuste no existe")
    pct = a.porcentaje if cambios.porcentaje is None else cambios.porcentaje
    monto = a.monto if cambios.monto is None else cambios.monto
    # Las mismas reglas que al crearlo: uno o el otro, nunca los dos, nunca cero.
    if pct and monto: raise HTTPException(400, "Poné porcentaje o monto, no los dos")
    if not pct and not monto: raise HTTPException(400, "El ajuste no puede ser 0")
    if pct < -100 or pct > 100: raise HTTPException(400, "Porcentaje inválido (-100 a 100)")
    if cambios.nombre is not None:
        if not cambios.nombre.strip(): raise HTTPException(400, "Falta el nombre")
        # NO se arrastra: el nombre del ajuste sale impreso en el ticket, así que
        # es lo que se le dijo al cliente ese día. Ver el criterio de arriba.
        a.nombre = cambios.nombre.strip()
    a.porcentaje = pct; a.monto = monto
    db.commit(); return {"ok": True}

@app.delete("/api/ajustes-item/{aj_id}")
def borrar_ajuste_item(aj_id: int, _ = Depends(usuario_actual), db: Session = Depends(get_db)):
    a = db.get(models.AjusteItem, aj_id)
    if not a: raise HTTPException(404, "Ajuste no existe")
    a.activo = False; db.commit(); return {"ok": True}

# ---------- backup completo (solo dueño) ----------
# Versión del formato del JSON, que `restaurar_backup.py` mira para saber cuál
# leyó: la 1 guardaba las fechas en hora argentina y sin offset, la 2 en UTC con
# el "+00:00" escrito.
BACKUP_VERSION = 2

def _iso_utc(dt):
    """Fecha en ISO con el offset explícito, o None. Lo que hay en la base es
    UTC sin marcar, así que a lo naive se le pone el UTC que ya tenía."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()

def armar_backup(db) -> dict:
    """Todas las tablas en un dict: es el formato en el que el backup viaja.

    Aparte del endpoint porque también lo arma `levantar_local.py`. Un .dump de
    PostgreSQL solo lo abre pg_restore; este JSON lo lee cualquier PC que tenga
    Python, que es lo único que hay en una máquina donde no se puede instalar.
    """
    data = {
        "version": BACKUP_VERSION,
        # Informativa: la mira una persona, no el importador, así que va en hora
        # argentina. Con el -03:00 puesto de verdad: hora_argentina() resta las
        # tres horas pero deja el tzinfo en UTC, y eso acá saldría escrito como
        # un "+00:00" que miente sobre lo que dice el número.
        "fecha_backup": fecha_hora_now_utc().astimezone(ARGENTINA).isoformat(),
        "items": [
            {"id": i.id, "categoria": i.categoria, "nombre": i.nombre, "precio": i.precio,
             # Va guardado y no recalculado al restaurar: calcular_transfer da el
             # valor de catálogo, pero este puede haberse editado a mano.
             "precio_transfer": i.precio_transfer,
             "es_producto": i.es_producto, "es_comision": bool(i.es_comision),
             "es_depilacion": bool(i.es_depilacion),
             "comision_pct": i.comision_pct, "duracion_min": i.duracion_min,
             "stock_actual": i.stock_actual,
             "stock_minimo": i.stock_minimo, "activo": i.activo}
            for i in db.query(models.Item).all()
        ],
        "ventas": [
            {"id": v.id, "fecha": _iso_utc(v.fecha), "forma_pago": v.forma_pago,
             "alias": v.alias, "cliente": v.cliente, "peluquero": v.peluquero, "total": v.total,
             "lineas": [
                 {"id": l.id, "item_id": l.item_id, "nombre": l.nombre,
                  "cantidad": l.cantidad, "precio_unit": l.precio_unit,
                  "dificultad": l.dificultad, "subtotal": l.subtotal}
                 for l in v.lineas
             ]}
            for v in db.query(models.Venta).order_by(models.Venta.fecha).all()
        ],
        "egresos": [
            {"id": e.id, "numero": e.numero, "fecha": _iso_utc(e.fecha), "tipo": e.tipo,
             "concepto": e.concepto, "monto": e.monto,
             "forma_pago": e.forma_pago, "notas": e.notas, "privado": bool(e.privado),
             # Las marcas del día de depilación. Sin ellas, una base restaurada
             # vuelve a ofrecer cargar la máquina y el pago a la ayudante de un
             # día ya cerrado, y las horas de la ayudante se pagarían dos veces.
             "ayudante": bool(e.ayudante), "maquina": bool(e.maquina),
             "empleado_id": e.empleado_id,
             # De qué sesión se resta: sin esto, la máquina queda fuera del reparto.
             "depilacion": bool(e.depilacion), "sesion_id": e.sesion_id,
             "anulado": bool(e.anulado), "anulado_por": e.anulado_por,
             "anulado_motivo": e.anulado_motivo,
             "anulado_en": _iso_utc(e.anulado_en)}
            for e in db.query(models.Egreso).order_by(models.Egreso.fecha).all()
        ],
        "empleados": [
            # Con el código: sin él, una base restaurada deja a todas afuera de su
            # propia pantalla de sueldos hasta que la dueña los vuelva a cargar.
            {"id": e.id, "nombre": e.nombre, "activo": e.activo,
             "pin_salt": e.pin_salt, "pin_hash": e.pin_hash, "codigo": e.codigo,
             "valor_hora": e.valor_hora, "cobra_sueldo": bool(e.cobra_sueldo),
             "fijo_semanal": e.fijo_semanal, "fijo_desde": e.fijo_desde}
            for e in db.query(models.Empleado).all()
        ],
        "liquidaciones": [
            {"id": l.id, "empleado_id": l.empleado_id, "cerrada": _iso_utc(l.cerrada),
             "desde": l.desde, "hasta": l.hasta, "valor_hora": l.valor_hora,
             "comision_pct": l.comision_pct, "minutos_total": l.minutos_total,
             "minutos_comision": l.minutos_comision, "minutos_pagados": l.minutos_pagados,
             "depilacion": bool(l.depilacion), "recaudado": l.recaudado, "gastos": l.gastos,
             "total_comisiones": l.total_comisiones, "total_horas": l.total_horas,
             "total": l.total, "notas": l.notas, "egreso_id": l.egreso_id,
             "parcial": bool(l.parcial), "sesion_id": l.sesion_id,
             "descuentos": l.descuentos, "egreso2_id": l.egreso2_id, "total_fijo": l.total_fijo,
             "hasta_original": l.hasta_original, "corregido_por": l.corregido_por,
             "corregido_motivo": l.corregido_motivo, "corregido_en": _iso_utc(l.corregido_en)}
            for l in db.query(models.Liquidacion).order_by(models.Liquidacion.id).all()
        ],
        "movimientos_sueldo": [
            {"id": m.id, "empleado_id": m.empleado_id, "tipo": m.tipo, "fecha": m.fecha,
             "monto": m.monto, "forma_pago": m.forma_pago, "efectivo": m.efectivo,
             "egreso_id": m.egreso_id, "egreso2_id": m.egreso2_id, "item_id": m.item_id,
             "nombre": m.nombre, "cantidad": m.cantidad, "precio_lista": m.precio_lista,
             "liquidacion_id": m.liquidacion_id, "usuario": m.usuario, "clave": m.clave,
             "anulado": bool(m.anulado), "anulado_por": m.anulado_por,
             "anulado_motivo": m.anulado_motivo, "anulado_en": _iso_utc(m.anulado_en),
             "creado": _iso_utc(m.creado)}
            for m in db.query(models.MovimientoSueldo).order_by(models.MovimientoSueldo.id).all()
        ],
        "horas_trabajadas": [
            {"id": h.id, "empleado_id": h.empleado_id, "fecha": h.fecha,
             "minutos": h.minutos, "desde": h.desde, "hasta": h.hasta,
             "desde2": h.desde2, "hasta2": h.hasta2, "desde3": h.desde3, "hasta3": h.hasta3,
             "desde4": h.desde4, "hasta4": h.hasta4, "falta": bool(h.falta),
             "liquidacion_id": h.liquidacion_id,
             "cargado": _iso_utc(h.cargado)}
            for h in db.query(models.HoraTrabajada).order_by(models.HoraTrabajada.id).all()
        ],
        "trabajos_comision": [
            {"id": t.id, "linea_id": t.linea_id, "empleado_id": t.empleado_id,
             "item_id": t.item_id, "nombre": t.nombre, "cantidad": t.cantidad,
             "fecha": t.fecha, "minutos": t.minutos, "liquidacion_id": t.liquidacion_id,
             "base": t.base, "comision": t.comision}
            for t in db.query(models.TrabajoComision).order_by(models.TrabajoComision.id).all()
        ],
        "formas_pago": [
            {"id": f.id, "nombre": f.nombre, "activo": f.activo}
            for f in db.query(models.FormaPago).all()
        ],
        "sesiones_depilacion": [
            {"id": s.id, "numero": s.numero, "empleado_id": s.empleado_id,
             "abierta": _iso_utc(s.abierta), "cerrada": _iso_utc(s.cerrada),
             "reparto_efectivo": bool(s.reparto_efectivo), "notas": s.notas}
            for s in db.query(models.SesionDepilacion).order_by(models.SesionDepilacion.id).all()
        ],
        "correcciones_sesion": [
            {"id": x.id, "sesion_id": x.sesion_id, "fecha": _iso_utc(x.fecha),
             "usuario": x.usuario, "detalle": x.detalle,
             "parte_antes": x.parte_antes, "parte_despues": x.parte_despues}
            for x in db.query(models.CorreccionSesion).order_by(models.CorreccionSesion.id).all()
        ],
        "tipos_egreso": [
            {"id": t.id, "nombre": t.nombre, "activo": t.activo, "privado": bool(t.privado)}
            for t in db.query(models.TipoEgreso).all()
        ],
        "usuarios": [
            {"id": u.id, "usuario": u.usuario, "rol": u.rol,
             "salt": u.salt, "hash": u.hash}
            for u in db.query(models.Usuario).all()
        ],
        "config": [
            {"clave": c.clave, "valor": c.valor}
            for c in db.query(models.Config).all()
        ],
        "fondo_caja": [
            {"fecha": f.fecha, "monto": f.monto}
            for f in db.query(models.FondoCaja).all()
        ],
        "alias": [
            {"id": a.id, "nombre": a.nombre, "activo": a.activo}
            for a in db.query(models.Alias).all()
        ],
        "senas": [
            {"id": x.id, "numero": x.numero, "cliente_id": x.cliente_id, "fecha": _iso_utc(x.fecha),
             "monto": x.monto, "forma_pago": x.forma_pago, "con_descuento": bool(x.con_descuento),
             "negocio": x.negocio,
             "alias": x.alias, "notas": x.notas, "comprobante_id": x.comprobante_id,
             "anulada": x.anulada, "usuario": x.usuario,
             "anulado_por": x.anulado_por, "anulado_motivo": x.anulado_motivo,
             "anulado_en": _iso_utc(x.anulado_en)}
            for x in db.query(models.Sena).all()
        ],
        "turnos": [
            # cliente_id es el vínculo al cliente registrado; `cliente` es solo el
            # nombre suelto. Sin el id, al restaurar los turnos quedaban huérfanos.
            {"id": t.id, "fecha": t.fecha, "hora": t.hora, "cliente_id": t.cliente_id,
             "cliente": t.cliente, "servicio": t.servicio, "peluquero": t.peluquero,
             "notas": t.notas, "activo": t.activo, "duracion_min": t.duracion_min}
            for t in db.query(models.Turno).order_by(models.Turno.fecha, models.Turno.hora).all()
        ],
        "horarios_empleado": [
            {"id": h.id, "empleado_id": h.empleado_id, "dia_semana": h.dia_semana,
             "desde": h.desde, "hasta": h.hasta}
            for h in db.query(models.HorarioEmpleado).all()
        ],
        "excepciones_horario": [
            {"id": x.id, "empleado_id": x.empleado_id, "fecha": x.fecha,
             "desde": x.desde, "hasta": x.hasta, "motivo": x.motivo, "a_cargo": x.a_cargo}
            for x in db.query(models.ExcepcionHorario).all()
        ],
        "notas_diarias": [
            {"id": n.id, "fecha": n.fecha, "texto": n.texto,
             "creada": _iso_utc(n.creada), "activo": n.activo}
            for n in db.query(models.NotaDiaria).order_by(models.NotaDiaria.fecha).all()
        ],
        "movimientos_stock": [
            {"id": m.id, "item_id": m.item_id, "fecha": _iso_utc(m.fecha),
             "tipo": m.tipo, "antes": m.antes, "despues": m.despues,
             "cambio": m.cambio, "motivo": m.motivo, "usuario": m.usuario}
            for m in db.query(models.MovimientoStock).order_by(models.MovimientoStock.fecha).all()
        ],
        "clientes": [
            {"id": c.id, "nombre": c.nombre, "telefono": c.telefono, "alias": c.alias,
             "notas": c.notas, "direccion": c.direccion, "dni": c.dni,
             "activo": c.activo, "creado": _iso_utc(c.creado)}
            for c in db.query(models.Cliente).all()
        ],
        "descuentos": [
            {"id": d.id, "nombre": d.nombre, "porcentaje": d.porcentaje,
             "mostrar_motivo": d.mostrar_motivo, "activo": d.activo}
            for d in db.query(models.Descuento).all()
        ],
        "comprobantes": [
            {"id": c.id, "tipo": c.tipo, "numero": c.numero, "fecha": _iso_utc(c.fecha),
             "cargado": _iso_utc(c.cargado),
             "cliente_id": c.cliente_id, "cliente_nombre": c.cliente_nombre,
             "peluquero": c.peluquero, "total_lista": c.total_lista,
             "extra_dificultad": c.extra_dificultad, "descuento_pct": c.descuento_pct,
             "descuento_nombre": c.descuento_nombre, "forma_pago": c.forma_pago,
             "mostrar_motivo": c.mostrar_motivo, "convertido_de": c.convertido_de,
             "depilacion": bool(c.depilacion), "activo": c.activo, "sesion_id": c.sesion_id,
             "clave": c.clave,
             "lineas": [
                 {"id": l.id, "item_id": l.item_id, "nombre": l.nombre,
                  "cantidad": l.cantidad, "precio_unit": l.precio_unit,
                  "precio_efectivo": l.precio_efectivo, "dificultad": l.dificultad,
                  "ajuste_pct": l.ajuste_pct, "ajuste_monto": l.ajuste_monto,
                  "ajuste_nombre": l.ajuste_nombre, "subtotal": l.subtotal,
                  "es_depilacion": bool(l.es_depilacion)}
                 for l in c.lineas
             ],
             "extras": [{"id": e.id, "concepto": e.concepto, "monto": e.monto} for e in c.extras],
             "anulado_por": c.anulado_por,
             "anulado_motivo": c.anulado_motivo,
             "anulado_en": _iso_utc(c.anulado_en)}
            for c in con_relaciones(db.query(models.Comprobante)).order_by(models.Comprobante.fecha).all()
        ],
        "ajustes_item": [
            {"id": a.id, "nombre": a.nombre, "porcentaje": a.porcentaje,
             "monto": a.monto, "activo": a.activo}
            for a in db.query(models.AjusteItem).all()
        ],
        "pagos": [
            {"id": p.id, "comprobante_id": p.comprobante_id, "fecha": _iso_utc(p.fecha),
             "monto": p.monto, "saldado": p.saldado, "forma_pago": p.forma_pago,
             "alias": p.alias, "desc_aplicado": p.desc_aplicado, "sena_id": p.sena_id,
             "usuario": p.usuario, "clave": p.clave,
             "anulado": bool(p.anulado), "anulado_por": p.anulado_por,
             "anulado_motivo": p.anulado_motivo, "anulado_en": _iso_utc(p.anulado_en)}
            for p in db.query(models.Pago).order_by(models.Pago.fecha).all()
        ],
    }

    return data


@app.get("/api/backup")
def backup_completo(_ = Depends(solo_dueno), db: Session = Depends(get_db)):
    """Descarga un JSON con TODAS las tablas para backup offline."""
    import json as _json
    contenido = _json.dumps(armar_backup(db), ensure_ascii=False, indent=2)
    buffer = io.BytesIO(contenido.encode("utf-8"))
    nombre = f"backup_pelu_{hora_argentina(fecha_hora_now_utc()).strftime('%Y%m%d_%H%M')}.json"

    return StreamingResponse(
        buffer,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={nombre}"})

# ---------- frontend ----------
# Ruta → página. De acá salen las rutas y la lista de lo que guarda la app instalada.
PANTALLAS = {
    "/": "facturar", "/login": "login", "/facturar": "facturar", "/agenda": "agenda",
    "/depilacion": "depilacion", "/admin": "admin", "/caja": "caja",
    "/inventario": "inventario", "/sueldos": "sueldos", "/clientes": "clientes",
    "/reportes": "reportes", "/cuenta": "cuenta", "/historial": "historial",
    "/ticket": "ticket",
}

def _pagina(archivo):
    return lambda: FileResponse(f"static/{archivo}.html")

if os.path.isdir("static"):
    for _ruta, _archivo in PANTALLAS.items():
        app.add_api_route(_ruta, _pagina(_archivo), methods=["GET"])
    app.mount("/static", StaticFiles(directory="static"), name="static")

    # Se arma una vez al arrancar: cada deploy arranca de nuevo y trae su versión.
    SERVICE_WORKER = pwa.armar_sw("static", list(PANTALLAS))

    # En la raíz y no en /static/: un service worker solo controla lo que está
    # debajo de donde se sirve.
    @app.get("/sw.js")
    def service_worker():
        return Response(SERVICE_WORKER, media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})

# Al final del archivo: usa funciones de la cuenta de depilación que se definen más arriba.
try:
    migrar_cierres_por_senas()
except Exception as _e:
    print('Aviso: no se pudieron corregir los cierres de depilación:', _e)
