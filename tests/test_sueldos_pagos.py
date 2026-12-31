"""Pagar hasta un día, el pago mixto, los adelantos y los productos que se descuentan.

Por HTTP, como test_anulaciones: lo que es solo de la dueña lo frena un
`Depends`, y el código de la empleada también.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main
import models
from database import get_db
from main import app, token_sueldo, usuario_actual

DUENO = {"usuario": "ivana", "rol": "dueno"}
EMPLEADO = {"usuario": "local", "rol": "empleado"}


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'prueba.db'}",
                           connect_args={"check_same_thread": False})
    models.Base.metadata.create_all(engine)
    sesion = sessionmaker(bind=engine, autoflush=False)()
    app.dependency_overrides[get_db] = lambda: (yield sesion)
    app.dependency_overrides[usuario_actual] = lambda: DUENO
    yield sesion
    app.dependency_overrides.clear()
    sesion.close()


@pytest.fixture
def api(db):
    return TestClient(app)


def como_ella(emp):
    """La empleada que entró con su código."""
    app.dependency_overrides[usuario_actual] = lambda: EMPLEADO
    app.dependency_overrides[token_sueldo] = lambda: emp.id
    return TestClient(app)


def dias_abiertos(n=2):
    """Los últimos `n` días vividos en que el local abre. Un domingo el último es el
    sábado, y un adelanto de hoy cae después: esos tests pagan hasta hoy."""
    f, salida = main.hoy_argentina(), []
    while len(salida) < n:
        if f.weekday() not in main.DIAS_CERRADO: salida.append(f.isoformat())
        f -= timedelta(days=1)
    return salida[::-1]


def carla(db):
    e = models.Empleado(nombre="Carla", activo=True, cobra_sueldo=True, valor_hora=6000)
    db.add(e); db.commit()
    return e


def servicio(db, **mas):
    it = models.Item(categoria="Color", nombre=mas.pop("nombre", "Color raíz"), precio=20000,
                     precio_transfer=22300, activo=True, es_comision=True, comision_pct=40,
                     **mas)
    db.add(it); db.commit()
    return it


def horas(api, emp, fecha, desde, hasta):
    r = api.put("/api/sueldos/horas", json={"empleado_id": emp.id, "fecha": fecha,
                                            "tandas": [{"desde": desde, "hasta": hasta}]})
    assert r.status_code == 200, r.text


def trabajo(api, emp, item, fecha, **mas):
    r = api.post("/api/sueldos/trabajo-suelto", json={"empleado_id": emp.id, "item_id": item.id,
                                                      "fecha": fecha, "minutos": 60, **mas})
    assert r.status_code == 200, r.text


def pendiente(api, emp, hasta=None):
    return api.get(f"/api/sueldos/pendiente?empleado_id={emp.id}" + (f"&hasta={hasta}" if hasta else "")).json()


def pagar(api, hasta, *pagos):
    return api.post("/api/sueldos/pagar", json={"hasta": hasta, "pagos": list(pagos)})


# --- pagar hasta un día ---

def test_se_paga_hasta_el_dia_y_lo_de_despues_queda(db, api):
    e, it = carla(db), servicio(db)
    ayer, hoy = dias_abiertos()
    for f in (ayer, hoy):
        horas(api, e, f, "10:00", "18:00"); trabajo(api, e, it, f)
    # Cada día: comisión 8000 y 7 h a $6000 = 42000.
    assert pendiente(api, e, ayer)["total"] == 50000
    r = pagar(api, ayer, {"empleado_id": e.id})
    assert r.status_code == 200, r.text
    liq = db.query(models.Liquidacion).one()
    assert (liq.hasta, liq.total, liq.egreso.monto, liq.egreso.privado) == (ayer, 50000, 50000, True)
    assert api.delete(f"/api/egresos/{liq.egreso_id}").status_code == 409     # desde Caja no
    quedan = pendiente(api, e)
    assert [d["fecha"] for d in quedan["dias"] if d["minutos"]] == [hoy]
    assert quedan["total"] == 50000


def test_las_horas_de_los_trabajos_se_restan_del_mismo_dia(db, api):
    e = carla(db)
    largo = servicio(db, nombre="Alisado")
    ayer, hoy = dias_abiertos()
    horas(api, e, ayer, "10:00", "11:00"); trabajo(api, e, largo, ayer, minutos=180)
    horas(api, e, hoy, "10:00", "14:00")
    # Ayer el trabajo duró más que el día: cero horas, no menos. Hoy, 4 horas enteras.
    assert pendiente(api, e)["minutos_pagados"] == 240


def test_mixto_son_dos_egresos(db, api):
    e, it = carla(db), servicio(db)
    (hoy,) = dias_abiertos(1)
    horas(api, e, hoy, "10:00", "18:00"); trabajo(api, e, it, hoy)
    assert pagar(api, hoy, {"empleado_id": e.id, "forma_pago": "Mixto", "efectivo": 60000}).status_code == 400
    r = pagar(api, hoy, {"empleado_id": e.id, "forma_pago": "Mixto", "efectivo": 20000})
    assert r.status_code == 200, r.text
    assert sorted((x.forma_pago, x.monto) for x in db.query(models.Egreso)) == [
        ("Efectivo", 20000), ("Transferencia", 30000)]
    assert api.get("/api/sueldos/liquidaciones").json()[0]["forma_pago"] == "Mixto"


def test_un_dia_con_trabajos_y_sin_horario_frena(db, api):
    e, it = carla(db), servicio(db)
    (hoy,) = dias_abiertos(1)
    trabajo(api, e, it, hoy)
    r = pagar(api, hoy, {"empleado_id": e.id})
    assert r.status_code == 400 and "falta el horario" in r.json()["detail"]


def test_pagar_es_de_la_duena(db, api):
    e, it = carla(db), servicio(db)
    (hoy,) = dias_abiertos(1)
    horas(api, e, hoy, "10:00", "18:00")
    assert pagar(como_ella(e), hoy, {"empleado_id": e.id}).status_code == 403


# --- adelantos ---

def test_el_adelanto_sale_de_la_caja_y_se_descuenta(db, api):
    e, it = carla(db), servicio(db)
    (hoy,) = dias_abiertos(1)
    horas(api, e, hoy, "10:00", "18:00"); trabajo(api, e, it, hoy)
    r = como_ella(e).post("/api/sueldos/adelanto", json={"empleado_id": e.id, "monto": 15000})
    assert r.status_code == 200, r.text
    eg = db.query(models.Egreso).one()
    # Lo dio el empleado: si fuera privado, su arqueo pediría plata que no ve salir.
    assert (eg.monto, eg.forma_pago, eg.privado) == (15000, "Efectivo", False)
    app.dependency_overrides[usuario_actual] = lambda: DUENO
    assert pendiente(api, e)["total"] == 50000 - 15000
    assert pagar(api, main.hoy_argentina().isoformat(), {"empleado_id": e.id}).status_code == 200
    liq = db.query(models.Liquidacion).one()
    assert (liq.descuentos, liq.total) == (15000, 35000)
    assert db.query(models.MovimientoSueldo).one().liquidacion_id == liq.id


def test_si_los_adelantos_cubren_todo_no_se_paga(db, api):
    e, it = carla(db), servicio(db)
    (hoy,) = dias_abiertos(1)
    horas(api, e, hoy, "10:00", "11:00")
    api.post("/api/sueldos/adelanto", json={"empleado_id": e.id, "monto": 20000})
    r = pagar(api, main.hoy_argentina().isoformat(), {"empleado_id": e.id})
    assert r.status_code == 400 and "cubren" in r.json()["detail"]


def test_un_adelanto_reintentado_no_sale_dos_veces(db, api):
    e = carla(db)
    pedido = {"empleado_id": e.id, "monto": 10000, "clave": "adelanto-1"}
    a, b = api.post("/api/sueldos/adelanto", json=pedido), api.post("/api/sueldos/adelanto", json=pedido)
    assert a.json()["id"] == b.json()["id"]
    assert db.query(models.Egreso).count() == 1
    assert api.post("/api/sueldos/adelanto", json={**pedido, "monto": 12000}).status_code == 409


def test_anular_un_adelanto_devuelve_la_plata(db, api):
    e = carla(db)
    m = api.post("/api/sueldos/adelanto", json={"empleado_id": e.id, "monto": 10000,
                                                "forma_pago": "Mixto", "efectivo": 4000}).json()
    assert db.query(models.Egreso).count() == 2
    eg = db.query(models.Egreso).first()
    assert api.delete(f"/api/egresos/{eg.id}").status_code == 409     # desde Caja no
    assert api.delete(f"/api/sueldos/movimientos/{m['id']}").status_code == 400   # sin motivo
    assert api.delete(f"/api/sueldos/movimientos/{m['id']}?motivo=Se arrepintió").status_code == 200
    assert db.query(models.Egreso).count() == 0
    assert pendiente(api, e)["descuentos"] == 0


def test_la_empleada_no_anula_uno_de_ayer(db, api):
    e = carla(db)
    m = api.post("/api/sueldos/adelanto", json={"empleado_id": e.id, "monto": 10000}).json()
    db.get(models.MovimientoSueldo, m["id"]).fecha = (main.hoy_argentina() - timedelta(days=1)).isoformat()
    db.commit()
    r = como_ella(e).delete(f"/api/sueldos/movimientos/{m['id']}?motivo=Me equivoqué")
    assert r.status_code == 403


# --- productos ---

def test_el_producto_sale_del_stock_y_vuelve_al_anularlo(db, api):
    e = carla(db)
    p = models.Item(categoria="Productos", nombre="Shampoo", precio=18500, precio_transfer=20600,
                    activo=True, es_producto=True, stock_actual=5)
    db.add(p); db.commit()
    r = como_ella(e).post("/api/sueldos/producto", json={"empleado_id": e.id, "item_id": p.id,
                                                         "cantidad": 2, "precio": 15000})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert p.stock_actual == 3
    assert (r.json()["monto"], r.json()["precio_lista"]) == (30000, 18500)
    assert db.query(models.Egreso).count() == 0          # no sale plata: se descuenta
    assert como_ella(e).delete(f"/api/sueldos/movimientos/{r.json()['id']}?motivo=Lo devolvió").status_code == 200
    db.expire_all()
    assert p.stock_actual == 5


def test_a_una_se_le_paga_hasta_otro_dia(db, api):
    e, it = carla(db), servicio(db)
    ayer, hoy = dias_abiertos()
    for f in (ayer, hoy):
        horas(api, e, f, "10:00", "18:00"); trabajo(api, e, it, f)
    r = pagar(api, hoy, {"empleado_id": e.id, "hasta": ayer})
    assert r.status_code == 200, r.text
    assert db.query(models.Liquidacion).one().hasta == ayer
    assert [d["fecha"] for d in pendiente(api, e)["dias"] if d["minutos"]] == [hoy]


def test_el_periodo_dice_desde_cuando_corre(db, api, monkeypatch):
    # Un miércoles: un domingo o un lunes el último día abierto no es hoy, y
    # pagado hasta el sábado todavía corren los días de la pelu cerrada.
    monkeypatch.setattr(main, "hoy_argentina", lambda: main.date(2026, 12, 9))
    e, it = carla(db), servicio(db)
    ayer, hoy = dias_abiertos()
    for f in (ayer, hoy):
        horas(api, e, f, "10:00", "18:00"); trabajo(api, e, it, f)
    assert pendiente(api, e)["inicio"] <= ayer
    assert pagar(api, ayer, {"empleado_id": e.id}).status_code == 200
    # El día después del pago, aunque en el medio haya días cerrados sin nada.
    siguiente = (main.date.fromisoformat(ayer) + timedelta(days=1)).isoformat()
    assert pendiente(api, e)["inicio"] == siguiente
    assert pagar(api, hoy, {"empleado_id": e.id}).status_code == 200
    r = pendiente(api, e)
    assert r["inicio"] > r["hasta"]          # al día: la pantalla dice "pagado hasta hoy"


# --- fijo por semana ---

def test_el_fijo_se_suma_cada_viernes_y_se_paga_por_semana(db, api):
    e = carla(db)
    assert api.put(f"/api/empleados/{e.id}", json={"fijo_semanal": 80000}).status_code == 200
    hoy = main.hoy_argentina()
    v = hoy - timedelta(days=(hoy.weekday() - 4) % 7)            # el último viernes vivido
    e.fijo_desde = (v - timedelta(days=30)).isoformat()          # como si se lo hubieran puesto hace un mes
    db.add(models.Liquidacion(empleado_id=e.id, desde=(v - timedelta(days=20)).isoformat(),
                              hasta=(v - timedelta(days=14)).isoformat(), total=0))
    db.commit()
    r = pendiente(api, e)
    assert (r["semanas_fijo"], r["total_fijo"], r["total"]) == (2, 160000, 160000)
    # Pagado hasta el jueves, la semana de ese viernes queda para el próximo pago.
    jueves = (v - timedelta(days=1)).isoformat()
    assert pagar(api, jueves, {"empleado_id": e.id}).status_code == 200
    liq = db.query(models.Liquidacion).order_by(models.Liquidacion.id.desc()).first()
    assert (liq.total_fijo, liq.total, liq.egreso.monto) == (80000, 80000, 80000)
    assert pendiente(api, e)["total_fijo"] == 80000


def test_el_fijo_es_de_quien_cobra_sueldo(db, api):
    e = models.Empleado(nombre="German", activo=True, cobra_sueldo=False)
    db.add(e); db.commit()
    assert api.put(f"/api/empleados/{e.id}", json={"fijo_semanal": 80000}).status_code == 400
    assert como_ella(e).put(f"/api/empleados/{e.id}", json={"fijo_semanal": 80000}).status_code == 403


def test_poner_el_fijo_no_cobra_semanas_de_antes(db, api):
    e = carla(db)
    hoy = main.hoy_argentina()
    db.add(models.Liquidacion(empleado_id=e.id, desde=(hoy - timedelta(days=60)).isoformat(),
                              hasta=(hoy - timedelta(days=42)).isoformat(), total=0))
    db.commit()
    assert api.put(f"/api/empleados/{e.id}", json={"fijo_semanal": 100000}).status_code == 200
    r = pendiente(api, e)
    # Solo la semana en curso, y recién cuando llega su viernes.
    assert r["semanas_fijo"] == (1 if hoy.weekday() == 4 else 0)
    assert api.put(f"/api/empleados/{e.id}", json={"fijo_semanal": 0}).status_code == 200
    db.expire_all()
    assert (e.fijo_semanal, e.fijo_desde) == (None, None)


def test_el_detalle_del_cobro_dice_de_que_ticket_salio_cada_trabajo(db, api):
    e = carla(db)
    comp = models.Comprobante(tipo="ticket", numero=233, cliente_nombre="Jimena Soler", fecha=main.fecha_hora_now_utc())
    db.add(comp); db.flush()
    linea = models.ComprobanteLinea(comprobante_id=comp.id, nombre="Color raíz", cantidad=1, precio_unit=22300)
    liq = models.Liquidacion(empleado_id=e.id, desde="2026-11-21", hasta="2026-11-27", total=8000)
    db.add_all([linea, liq]); db.flush()
    db.add_all([models.TrabajoComision(linea_id=linea.id, empleado_id=e.id, nombre="Color raíz", fecha="2026-11-21",
                                       minutos=60, liquidacion_id=liq.id, base=20000, comision=8000),
                models.TrabajoComision(empleado_id=e.id, nombre="Lavado", fecha="2026-11-21",
                                       minutos=30, liquidacion_id=liq.id, base=7000, comision=2800)])
    db.commit()
    trabajos = api.get(f"/api/sueldos/liquidaciones/{liq.id}").json()["trabajos"]
    assert [(t["numero"], t["cliente"], t["suelto"]) for t in trabajos] == [
        (233, "Jimena Soler", False), (None, None, True)]


# --- correr para atrás el hasta de un pago ---

def recortar(api, liq, hasta, motivo="Se incluyó un día de más"):
    return api.post(f"/api/sueldos/liquidaciones/{liq.id}/recortar", json={"hasta": hasta, "motivo": motivo})


def test_el_dia_de_mas_vuelve_a_pendiente_y_lo_cobrado_queda_de_adelanto(db, api):
    e, it = carla(db), servicio(db)
    ayer, hoy = dias_abiertos()
    for f in (ayer, hoy):
        horas(api, e, f, "10:00", "18:00"); trabajo(api, e, it, f)
    assert pagar(api, hoy, {"empleado_id": e.id}).status_code == 200
    liq = db.query(models.Liquidacion).one()
    assert liq.total == 100000
    opciones = api.get(f"/api/sueldos/liquidaciones/{liq.id}/recortes").json()
    assert [(o["hasta"], o["total"], o["de_mas"]) for o in opciones] == [(ayer, 50000, 50000)]
    r = recortar(api, liq, ayer)
    assert r.status_code == 200, r.text
    db.refresh(liq)
    assert (liq.hasta, liq.hasta_original, liq.total, liq.total_comisiones, liq.total_horas) == \
           (ayer, hoy, 50000, 8000, 42000)
    assert (liq.minutos_total, liq.minutos_comision, liq.minutos_pagados) == (480, 60, 420)
    assert (liq.corregido_por, liq.corregido_motivo) == ("ivana", "Se incluyó un día de más")
    # La plata ya salió: el egreso se parte y la caja de ese día suma lo mismo.
    mov = db.query(models.MovimientoSueldo).one()
    assert (mov.tipo, mov.monto, mov.forma_pago, mov.liquidacion_id) == ("adelanto", 50000, "Efectivo", None)
    assert liq.egreso.monto + db.get(models.Egreso, mov.egreso_id).monto == 100000
    assert api.delete(f"/api/egresos/{mov.egreso_id}").status_code == 409   # se anula desde Sueldos
    # Hoy se vuelve a deber, y el adelanto lo compensa: no se cobra dos veces.
    p = pendiente(api, e)
    assert [d["fecha"] for d in p["dias"] if d["minutos"]] == [hoy]
    assert (p["total_comisiones"] + p["total_horas"], p["adelantos"], p["total"]) == (50000, 50000, 0)


def test_un_dia_de_mas_en_blanco_no_mueve_plata(db, api):
    e, it = carla(db), servicio(db)
    ayer, hoy = dias_abiertos()
    horas(api, e, ayer, "10:00", "18:00"); trabajo(api, e, it, ayer)
    assert pagar(api, hoy, {"empleado_id": e.id}).status_code == 200
    liq = db.query(models.Liquidacion).one()
    assert recortar(api, liq, ayer).json()["de_mas"] == 0
    db.refresh(liq)
    assert (liq.total, liq.egreso.monto, liq.egreso.concepto.endswith(f"a {main._dm(ayer)})")) == (50000, 50000, True)
    assert db.query(models.MovimientoSueldo).count() == 0
    # El día vuelve a estar para cargarle las horas.
    assert hoy in [d["fecha"] for d in pendiente(api, e)["dias"]]


def test_en_un_mixto_lo_de_mas_sale_primero_de_la_transferencia(db, api):
    e, it = carla(db), servicio(db)
    ayer, hoy = dias_abiertos()
    for f in (ayer, hoy):
        horas(api, e, f, "10:00", "18:00"); trabajo(api, e, it, f)
    assert pagar(api, hoy, {"empleado_id": e.id, "forma_pago": "Mixto", "efectivo": 70000}).status_code == 200
    liq = db.query(models.Liquidacion).one()
    assert recortar(api, liq, ayer).status_code == 200
    db.refresh(liq)
    mov = db.query(models.MovimientoSueldo).one()
    # Transferencia 30.000 entera al adelanto y 20.000 del efectivo.
    assert (mov.forma_pago, mov.efectivo, mov.monto) == ("Mixto", 20000, 50000)
    assert (liq.egreso.forma_pago, liq.egreso.monto, liq.egreso2_id) == ("Efectivo", 50000, None)
    por_forma = {}
    for x in db.query(models.Egreso).all():
        por_forma[x.forma_pago] = por_forma.get(x.forma_pago, 0) + x.monto
    assert por_forma == {"Efectivo": 70000, "Transferencia": 30000}


def test_solo_el_ultimo_pago_y_solo_la_duena(db, api):
    e, it = carla(db), servicio(db)
    ayer, hoy = dias_abiertos()
    for f in (ayer, hoy):
        horas(api, e, f, "10:00", "18:00"); trabajo(api, e, it, f)
    assert pagar(api, ayer, {"empleado_id": e.id}).status_code == 200
    assert pagar(api, hoy, {"empleado_id": e.id}).status_code == 200
    viejo, nuevo = db.query(models.Liquidacion).order_by(models.Liquidacion.id).all()
    assert recortar(api, viejo, ayer).status_code == 400
    assert recortar(api, nuevo, hoy).status_code == 400          # tiene que ir antes
    assert recortar(api, nuevo, ayer).status_code == 400         # queda vacío
    assert recortar(api, nuevo, hoy, motivo="").status_code == 400
    assert como_ella(e).post(f"/api/sueldos/liquidaciones/{nuevo.id}/recortar",
                             json={"hasta": ayer, "motivo": "porque sí"}).status_code == 403
