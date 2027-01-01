"""Restaura un backup JSON de /api/backup dentro de una base vacía.

    python3 restaurar_backup.py backup_pelu_20260905_2130.json \
        --destino sqlite:///revisado.db

Pide el destino a mano y se planta si la base tiene datos: el default es "no
piso nada", para que un comando por descuido no pueda apuntar a producción.
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

import models


def _a_utc_naive(iso, version):
    """Deja la fecha como la base la quiere: UTC y sin tzinfo.

    Los backups versión 1 la guardaban ya en hora argentina y sin offset, así
    que hay que devolverle las 3 horas o la caja de cada día cierra con los
    números de otro. Del 2 en adelante viene el '+00:00' escrito.
    """
    if not iso:
        return None
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    if version < 2:
        return dt + timedelta(hours=3)
    return dt


# Orden de inserción: cada tabla va después de aquellas a las que apunta con una
# clave foránea. comprobantes se apunta a sí misma (convertido_de) y por eso se
# carga en dos pasadas, más abajo.
ORDEN = [
    ("items", models.Item, ["id", "categoria", "nombre", "precio", "precio_transfer",
                            "es_producto", "es_comision", "es_depilacion", "comision_pct",
                            "duracion_min", "stock_actual",
                            "stock_minimo", "activo"], []),
    ("clientes", models.Cliente, ["id", "nombre", "telefono", "alias", "notas",
                                  "direccion", "dni", "activo"], ["creado"]),
    ("formas_pago", models.FormaPago, ["id", "nombre", "activo"], []),
    ("empleados", models.Empleado, ["id", "nombre", "activo", "pin_salt", "pin_hash",
                                    "codigo", "valor_hora", "cobra_sueldo", "fijo_semanal", "fijo_desde"], []),
    # Antes que egresos, comprobantes y liquidaciones, que la apuntan.
    ("sesiones_depilacion", models.SesionDepilacion,
     ["id", "numero", "empleado_id", "reparto_efectivo", "notas"], ["abierta", "cerrada"]),
    ("correcciones_sesion", models.CorreccionSesion,
     ["id", "sesion_id", "usuario", "detalle", "parte_antes", "parte_despues"], ["fecha"]),
    ("tipos_egreso", models.TipoEgreso, ["id", "nombre", "activo", "privado"], []),
    ("usuarios", models.Usuario, ["id", "usuario", "salt", "hash", "rol"], []),
    ("config", models.Config, ["clave", "valor"], []),
    ("fondo_caja", models.FondoCaja, ["fecha", "monto"], []),
    ("alias", models.Alias, ["id", "nombre", "activo"], []),
    ("descuentos", models.Descuento, ["id", "nombre", "porcentaje",
                                      "mostrar_motivo", "activo"], []),
    ("ajustes_item", models.AjusteItem, ["id", "nombre", "porcentaje", "monto", "activo"], []),
    ("notas_diarias", models.NotaDiaria, ["id", "fecha", "texto", "activo"], ["creada"]),
    ("egresos", models.Egreso, ["id", "numero", "tipo", "concepto", "monto",
                                "forma_pago", "notas", "privado",
                                "ayudante", "maquina", "empleado_id",
                                "depilacion", "sesion_id",
                                "anulado", "anulado_por", "anulado_motivo"],
     ["fecha", "anulado_en"]),
    ("turnos", models.Turno, ["id", "fecha", "hora", "cliente_id", "cliente",
                              "servicio", "peluquero", "notas", "activo",
                              "duracion_min"], []),
    ("horarios_empleado", models.HorarioEmpleado,
     ["id", "empleado_id", "dia_semana", "desde", "hasta"], []),
    ("excepciones_horario", models.ExcepcionHorario,
     ["id", "empleado_id", "fecha", "desde", "hasta", "motivo", "a_cargo"], []),
    ("movimientos_stock", models.MovimientoStock, ["id", "item_id", "tipo", "antes",
                                                   "despues", "cambio", "motivo",
                                                   "usuario"], ["fecha"]),
    ("ventas", models.Venta, ["id", "forma_pago", "alias", "cliente",
                              "peluquero", "total"], ["fecha"]),
    ("pagos", models.Pago, ["id", "comprobante_id", "monto", "saldado", "forma_pago",
                            "alias", "desc_aplicado", "sena_id",
                            "usuario", "clave",
                            "anulado", "anulado_por", "anulado_motivo"],
     ["fecha", "anulado_en"]),
    ("senas", models.Sena, ["id", "numero", "cliente_id", "monto", "forma_pago", "con_descuento", "negocio", "alias",
                            "notas", "comprobante_id", "anulada", "usuario",
                            "anulado_por", "anulado_motivo"], ["fecha", "anulado_en"]),
    ("liquidaciones", models.Liquidacion,
     ["id", "empleado_id", "desde", "hasta", "valor_hora", "comision_pct",
      "minutos_total", "minutos_comision", "minutos_pagados",
      "total_comisiones", "total_horas", "total", "notas", "egreso_id", "parcial",
      "depilacion", "recaudado", "gastos", "sesion_id", "descuentos", "egreso2_id",
      "total_fijo", "hasta_original", "corregido_por", "corregido_motivo"],
     ["cerrada", "corregido_en"]),
    ("movimientos_sueldo", models.MovimientoSueldo,
     ["id", "empleado_id", "tipo", "fecha", "monto", "forma_pago", "efectivo", "egreso_id",
      "egreso2_id", "item_id", "nombre", "cantidad", "precio_lista", "liquidacion_id", "usuario",
      "clave", "anulado", "anulado_por", "anulado_motivo"], ["creado", "anulado_en"]),
    ("horas_trabajadas", models.HoraTrabajada,
     ["id", "empleado_id", "fecha", "minutos", "desde", "hasta", "desde2", "hasta2",
      "desde3", "hasta3", "desde4", "hasta4", "falta", "liquidacion_id"], ["cargado"]),
]

# Tablas que viven anidadas adentro de otra en el JSON.
ANIDADAS = [
    ("ventas", "lineas", models.VentaLinea, "venta_id",
     ["id", "item_id", "nombre", "cantidad", "precio_unit", "dificultad", "subtotal"]),
    ("comprobantes", "lineas", models.ComprobanteLinea, "comprobante_id",
     ["id", "item_id", "nombre", "cantidad", "precio_unit", "precio_efectivo",
      "dificultad", "ajuste_pct", "ajuste_monto", "ajuste_nombre", "subtotal",
      "es_depilacion"]),
    ("comprobantes", "extras", models.ComprobanteExtra, "comprobante_id",
     ["id", "concepto", "monto"]),
]

CAMPOS_COMPROBANTE = ["id", "tipo", "numero", "cliente_id", "cliente_nombre", "peluquero",
                      "total_lista", "extra_dificultad", "descuento_pct", "descuento_nombre",
                      "forma_pago", "mostrar_motivo", "depilacion", "activo", "sesion_id",
                      "clave", "anulado_por", "anulado_motivo"]


def _filas(datos, clave, campos, campos_fecha, version):
    salida = []
    for fila in datos.get(clave, []):
        d = {c: fila.get(c) for c in campos}
        for c in campos_fecha:
            d[c] = _a_utc_naive(fila.get(c), version)
        salida.append(d)
    return salida


def _insertar(db, modelo, filas):
    if filas:
        db.execute(modelo.__table__.insert(), filas)
    return len(filas)


def _revisar_esquema(engine):
    """Corta si al destino le faltan columnas, antes de escribir nada.

    `create_all` crea las tablas que faltan pero no agrega columnas a las que ya
    están: eso lo hace `migrar()`. Sin este corte, un destino viejo revienta a
    mitad de la carga y deja la base por la mitad.
    """
    from sqlalchemy import inspect
    insp = inspect(engine)
    faltan = []
    for tabla in models.Base.metadata.sorted_tables:
        if not insp.has_table(tabla.name):
            continue
        hay = {c["name"] for c in insp.get_columns(tabla.name)}
        faltan += [f"{tabla.name}.{c.name}" for c in tabla.columns if c.name not in hay]
    if faltan:
        sys.exit(f"Al destino le faltan columnas: {', '.join(faltan[:6])}"
                 f"{'...' if len(faltan) > 6 else ''}\n"
                 f"Es de una versión anterior de la app. Restaurá en un archivo nuevo, o "
                 f"levantá la app una vez apuntando ahí para que corran las migraciones.")


def _esta_vacia(db):
    """Mira las tablas donde vive lo que no se puede reponer a mano."""
    for modelo in (models.Comprobante, models.Cliente, models.Item, models.Pago):
        if db.scalar(select(func.count()).select_from(modelo.__table__)):
            return False
    return True


def _todas_las_tablas():
    """Todo lo que toca una restauración, en orden de carga.

    Una sola lista para vaciar y para reiniciar las secuencias: con dos, una
    tabla nueva entra en una y no en la otra. Las que no salen de ORDEN se
    insertan aparte, anidadas adentro del comprobante.
    """
    return ([m for _, m, _, _ in ORDEN]
            + [models.VentaLinea, models.ComprobanteLinea,
               models.ComprobanteExtra, models.Comprobante,
               models.TrabajoComision])


def _vaciar(db):
    # Al revés del orden de carga, para no chocar con las claves foráneas.
    for modelo in reversed(_todas_las_tablas()):
        db.execute(modelo.__table__.delete())


def _reiniciar_secuencias(db, engine):
    """En PostgreSQL la secuencia no se entera de los id que insertamos a mano.

    Sin esto arranca dando id 1 y el primer ticket revienta por clave
    duplicada. En SQLite no hace falta.
    """
    if not engine.url.get_backend_name().startswith("postgres"):
        return
    for modelo in _todas_las_tablas():
        tabla = modelo.__tablename__
        if "id" not in modelo.__table__.c:
            continue
        db.execute(text(
            "SELECT setval(pg_get_serial_sequence(:t, 'id'), "
            "COALESCE((SELECT MAX(id) FROM " + tabla + "), 0) + 1, false)"
        ), {"t": tabla})


def restaurar(archivo, destino, vaciar=False, sin_preguntar=False):
    with open(archivo, encoding="utf-8") as f:
        datos = json.load(f)

    # Los backups viejos no traían el campo: si no está, es de los que guardaban
    # la fecha en hora argentina.
    version = datos.get("version", 1)
    print(f"Backup versión {version}, del {datos.get('fecha_backup', '?')}")
    if "sesiones_depilacion" not in datos and any(c.get("depilacion") for c in datos.get("comprobantes", [])):
        print("OJO: este backup es de antes de que viajaran las sesiones de depilación.\n"
              "     Lo demás vuelve entero; los repartos de depilación, no.\n")
    if version > 2:
        sys.exit(f"El archivo dice ser versión {version} y este script llega hasta la 2.")

    engine = create_engine(destino)
    models.Base.metadata.create_all(engine)
    _revisar_esquema(engine)
    db = sessionmaker(bind=engine)()

    try:
        if not _esta_vacia(db):
            if not vaciar:
                sys.exit(
                    "La base de destino ya tiene datos. Restaurar acá los pisaría.\n"
                    "Apuntá a una base nueva, o pasá --vaciar si de verdad querés "
                    "borrar lo que hay."
                )
            if not sin_preguntar:
                print(f"\nEsto BORRA todo lo que hay en {destino} y lo reemplaza.")
                if input('Escribí BORRAR para seguir: ').strip() != "BORRAR":
                    sys.exit("Cancelado, no se tocó nada.")
            _vaciar(db)

        total = {}
        for clave, modelo, campos, campos_fecha in ORDEN:
            if clave in ("pagos", "senas"):
                continue   # después de comprobantes: apuntan a ellos
            total[clave] = _insertar(db, modelo, _filas(datos, clave, campos, campos_fecha, version))

        # Comprobantes en dos pasadas: primero todos sin convertido_de, después el
        # vínculo. Un presupuesto casi siempre tiene id menor que el ticket en que
        # se convirtió, pero "casi siempre" no alcanza para una clave foránea.
        comps = []
        for c in datos.get("comprobantes", []):
            d = {k: c.get(k) for k in CAMPOS_COMPROBANTE}
            d["fecha"] = _a_utc_naive(c.get("fecha"), version)
            d["cargado"] = _a_utc_naive(c.get("cargado"), version)
            d["anulado_en"] = _a_utc_naive(c.get("anulado_en"), version)
            d["convertido_de"] = None
            comps.append(d)
        total["comprobantes"] = _insertar(db, models.Comprobante, comps)

        for padre, hija, modelo, fk, campos in ANIDADAS:
            filas = []
            for p in datos.get(padre, []):
                for h in p.get(hija, []):
                    d = {c: h.get(c) for c in campos}
                    d[fk] = p.get("id")
                    filas.append(d)
            total[f"{padre}.{hija}"] = _insertar(db, modelo, filas)

        # Un backup de antes de que la línea guardara su marca la trae vacía: se
        # saca del ítem, que es lo mismo que hace la migración con la base viva.
        db.execute(text(
            "UPDATE comprobante_lineas SET es_depilacion = COALESCE("
            "(SELECT items.es_depilacion FROM items WHERE items.id = comprobante_lineas.item_id), FALSE) "
            "WHERE es_depilacion IS NULL"))

        # Después de las líneas, que se insertan anidadas dentro de los
        # comprobantes: cada trabajo apunta a una de ellas.
        total["trabajos_comision"] = _insertar(db, models.TrabajoComision, _filas(
            datos, "trabajos_comision",
            ["id", "linea_id", "empleado_id", "item_id", "nombre", "cantidad",
             "fecha", "minutos", "liquidacion_id", "base", "comision"],
            [], version))

        # Ojo: estas listas de campos repiten las de ORDEN. Si agregás una
        # columna a pagos o a señas, va en los dos lados o se pierde al
        # restaurar, sin error y sin aviso.
        # Las señas van ANTES que los pagos: un abono que salió de una seña la
        # apunta con una clave foránea.
        total["senas"] = _insertar(db, models.Sena, _filas(
            datos, "senas",
            ["id", "numero", "cliente_id", "monto", "forma_pago", "con_descuento", "negocio", "alias", "notas",
             "comprobante_id", "anulada", "usuario",
             "anulado_por", "anulado_motivo"],
            ["fecha", "anulado_en"], version))

        total["pagos"] = _insertar(db, models.Pago, _filas(
            datos, "pagos",
            ["id", "comprobante_id", "monto", "saldado", "forma_pago", "alias",
             "desc_aplicado", "sena_id",
             "usuario", "clave",
             "anulado", "anulado_por", "anulado_motivo"],
            ["fecha", "anulado_en"], version))

        vinculos = [{"_id": c["id"], "conv": c.get("convertido_de")}
                    for c in datos.get("comprobantes", []) if c.get("convertido_de")]
        for v in vinculos:
            db.execute(models.Comprobante.__table__.update()
                       .where(models.Comprobante.__table__.c.id == v["_id"])
                       .values(convertido_de=v["conv"]))

        _reiniciar_secuencias(db, engine)
        db.commit()
    except Exception:
        db.rollback()
        raise

    print("\nFilas restauradas:")
    for k, v in total.items():
        print(f"  {k:26} {v:>7}")

    # Control de plata: que la suma de los pagos que quedó en la base sea la
    # misma que traía el archivo. Si acá no da, algo se perdió en el camino y no
    # hay que confiar en esta base.
    esperado = sum(p.get("monto") or 0 for p in datos.get("pagos", []))
    quedo = db.scalar(select(func.coalesce(func.sum(models.Pago.monto), 0))) or 0
    print(f"\nSuma de pagos: archivo ${esperado:,} / base ${quedo:,}")
    if esperado != quedo:
        db.close()
        sys.exit("NO COINCIDE. La base restaurada no sirve, no la uses.")
    print("Coincide ✓")
    db.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Restaura un backup JSON de la peluquería.")
    ap.add_argument("archivo", help="el .json bajado de /api/backup")
    ap.add_argument("--destino", required=True,
                    help="URL de la base donde restaurar, ej: sqlite:///revisado.db")
    ap.add_argument("--vaciar", action="store_true",
                    help="borra lo que haya en el destino antes de restaurar")
    ap.add_argument("--sin-preguntar", action="store_true",
                    help="no pide confirmación al vaciar (para scripts)")
    a = ap.parse_args()
    restaurar(a.archivo, a.destino, a.vaciar, a.sin_preguntar)
