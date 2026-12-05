"""El horario del día en tandas y la duración de cada servicio en el catálogo.

Por HTTP, como test_sueldos_valores: los permisos y la validación viven en el
endpoint.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main
import models
from database import get_db
from main import app, usuario_actual

DUENO = {"usuario": "ivana", "rol": "dueno"}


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


def carla(db):
    e = models.Empleado(nombre="Carla", activo=True, cobra_sueldo=True, valor_hora=6000)
    db.add(e); db.commit()
    return e


def dia_abierto():
    """Un día ya vivido en el que el local abre, para que el resumen lo dibuje."""
    f = main.hoy_argentina()
    while f.weekday() in main.DIAS_CERRADO: f -= timedelta(days=1)
    return f.isoformat()


def el_dia(api, emp, fecha):
    r = api.get(f"/api/sueldos/pendiente?empleado_id={emp.id}").json()
    return next(d for d in r["dias"] if d["fecha"] == fecha)


def test_las_tandas_dan_los_minutos(db, api):
    e, f = carla(db), dia_abierto()
    r = api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f, "tandas": [
        {"desde": "10:00", "hasta": "13:30"}, {"desde": "14:30", "hasta": "19:00"}]})
    assert r.status_code == 200, r.text
    d = el_dia(api, e, f)
    assert d["minutos"] == 8 * 60
    assert d["tandas"] == [["10:00", "13:30"], ["14:30", "19:00"]]


@pytest.mark.parametrize("tandas", [
    [{"desde": "10:00", "hasta": "14:00"}, {"desde": "13:00", "hasta": "18:00"}],
    [{"desde": "14:00", "hasta": "10:00"}],
    [{"desde": f"{h:02d}:00", "hasta": f"{h:02d}:30"} for h in (8, 9, 10, 11, 12)],
    [{"desde": "09:00", "hasta": "11:00"}, {"desde": "12:00", "hasta": "13:00"}, {"desde": "12:30", "hasta": "14:00"}],
])
def test_un_horario_que_no_cierra_se_rebota(db, api, tandas):
    e = carla(db)
    r = api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": dia_abierto(), "tandas": tandas})
    assert r.status_code == 400


def test_sin_tandas_es_que_no_vino(db, api):
    e, f = carla(db), dia_abierto()
    api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f,
                                         "tandas": [{"desde": "10:00", "hasta": "18:00"}]})
    api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f, "tandas": []})
    assert db.query(models.HoraTrabajada).count() == 0


def test_un_dia_sin_horas_viene_en_blanco(db, api):
    """Aunque tenga horario en la agenda: lo carga ella, no se le propone nada."""
    e, f = carla(db), dia_abierto()
    dow = main.date.fromisoformat(f).weekday()
    db.add(models.HorarioEmpleado(empleado_id=e.id, dia_semana=dow, desde="10:00", hasta="19:00"))
    db.commit()
    d = el_dia(api, e, f)
    assert d["tandas"] == [] and "sugerido" not in d


def test_hasta_cuatro_tandas(db, api):
    e, f = carla(db), dia_abierto()
    tandas = [{"desde": "09:00", "hasta": "11:00"}, {"desde": "11:30", "hasta": "13:00"},
              {"desde": "14:00", "hasta": "16:00"}, {"desde": "16:15", "hasta": "18:00"}]
    r = api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f, "tandas": tandas})
    assert r.status_code == 200, r.text
    d = el_dia(api, e, f)
    assert d["minutos"] == 120 + 90 + 120 + 105 and len(d["tandas"]) == 4


def test_la_duracion_la_carga_ella_y_el_catalogo_no_la_mueve(db, api):
    e, f = carla(db), dia_abierto()
    it = models.Item(categoria="Color", nombre="Color raíz", precio=28000, precio_transfer=31200,
                     activo=True, es_comision=True, comision_pct=40, duracion_min=90)
    db.add(it); db.commit()
    sin = api.post("/api/sueldos/trabajo-suelto", json={"empleado_id": e.id, "item_id": it.id,
                                                        "fecha": f, "cantidad": 2})
    assert sin.status_code == 400
    r = api.post("/api/sueldos/trabajo-suelto", json={"empleado_id": e.id, "item_id": it.id,
                                                      "fecha": f, "cantidad": 2, "minutos": 150})
    assert r.status_code == 200, r.text
    api.put(f"/api/items/{it.id}", json={"duracion_min": 60})
    t = el_dia(api, e, f)["trabajos"][0]
    assert (t["minutos"], t["minutos_propios"], t["duracion_catalogo"]) == (150, True, 0)


def trabajo_sin_duracion(db, e, it, f):
    db.add(models.TrabajoComision(empleado_id=e.id, item_id=it.id, nombre=it.nombre,
                                  cantidad=2, fecha=f, minutos=0))
    db.commit()


def marcar_a_mano_desde(db, fecha):
    db.add(models.Config(clave=main.MARCA_DURACION_A_MANO, valor=fecha)); db.commit()


def test_sin_duracion_frena_el_pago(db, api):
    e, f = carla(db), dia_abierto()
    it = models.Item(categoria="Color", nombre="Color raíz", precio=28000, precio_transfer=31200,
                     activo=True, es_comision=True, comision_pct=40, duracion_min=90)
    db.add(it); db.commit()
    marcar_a_mano_desde(db, f)
    trabajo_sin_duracion(db, e, it, f)
    api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f,
                                         "tandas": [{"desde": "10:00", "hasta": "18:00"}]})
    r = api.post("/api/sueldos/pagar", json={"hasta": f, "pagos": [{"empleado_id": e.id}]})
    assert r.status_code == 400 and "sin duración" in r.json()["detail"]


def test_lo_de_antes_del_cambio_sigue_con_el_catalogo(db, api):
    e, f = carla(db), dia_abierto()
    it = models.Item(categoria="Color", nombre="Color raíz", precio=28000, precio_transfer=31200,
                     activo=True, es_comision=True, comision_pct=40, duracion_min=90)
    db.add(it); db.commit()
    marcar_a_mano_desde(db, (main.hoy_argentina() + timedelta(days=1)).isoformat())
    trabajo_sin_duracion(db, e, it, f)
    t = el_dia(api, e, f)["trabajos"][0]
    assert (t["minutos"], t["minutos_propios"]) == (180, False)
    # Lo que se cierra queda con su número aunque después cambie el catálogo.
    api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f,
                                         "tandas": [{"desde": "10:00", "hasta": "18:00"}]})
    r = api.post("/api/sueldos/pagar", json={"hasta": f, "pagos": [{"empleado_id": e.id}]})
    assert r.status_code == 200, r.text
    api.put(f"/api/items/{it.id}", json={"duracion_min": 30})
    db.expire_all()
    assert db.query(models.TrabajoComision).one().minutos == 180


def test_sin_duracion_en_ningun_lado_no_se_carga(db, api):
    e = carla(db)
    it = models.Item(categoria="Color", nombre="Alisado", precio=95000, precio_transfer=105600,
                     activo=True, es_comision=True, comision_pct=40)
    db.add(it); db.commit()
    r = api.post("/api/sueldos/trabajo-suelto", json={"empleado_id": e.id, "item_id": it.id,
                                                      "fecha": dia_abierto()})
    assert r.status_code == 400


# --- la pelu cerrada (domingo y lunes) ---

def dia_cerrado(db, e):
    """El último día de pelu cerrada ya vivido, con un pago anterior que lo deja a la vista."""
    f = main.hoy_argentina()
    while f.weekday() not in main.DIAS_CERRADO: f -= timedelta(days=1)
    db.add(models.Liquidacion(empleado_id=e.id, desde=(f - timedelta(days=7)).isoformat(),
                              hasta=(f - timedelta(days=1)).isoformat(), total=0))
    db.commit()
    return f.isoformat()


def test_la_pelu_cerrada_viene_cerrada_y_en_blanco(db, api):
    e = carla(db)
    f = dia_cerrado(db, e)
    db.add(models.HorarioEmpleado(empleado_id=e.id, dia_semana=2, desde="10:00", hasta="19:00"))
    db.commit()
    d = el_dia(api, e, f)
    assert d["cerrado"] and d["tandas"] == []


def test_un_trabajo_con_la_pelu_cerrada_no_frena_el_pago(db, api):
    e = carla(db)
    f = dia_cerrado(db, e)
    it = models.Item(categoria="Color", nombre="Color raíz", precio=28000, precio_transfer=31200,
                     activo=True, es_comision=True, comision_pct=40, duracion_min=90)
    db.add(it); db.commit()
    api.post("/api/sueldos/trabajo-suelto", json={"empleado_id": e.id, "item_id": it.id, "fecha": f,
                                                   "minutos": 90})
    r = api.post("/api/sueldos/pagar", json={"hasta": f, "pagos": [{"empleado_id": e.id}]})
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 11200          # la comisión sola, sin horas


# --- "no vine" ---

def test_no_vine_queda_dicho_y_se_deshace(db, api):
    e, f = carla(db), dia_abierto()
    assert api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f, "falta": True}).status_code == 200
    d = el_dia(api, e, f)
    assert (d["falta"], d["minutos"]) == (True, 0)
    reg = api.get("/api/sueldos/registro?dias=7").json()
    assert sum(s["faltas"] for s in reg["empleadas"][0]["semanas"]) == 1
    api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f, "tandas": []})
    assert el_dia(api, e, f)["falta"] is False
    assert db.query(models.HoraTrabajada).count() == 0


def test_con_trabajos_ese_dia_no_se_marca_falta(db, api):
    e, f = carla(db), dia_abierto()
    it = models.Item(categoria="Color", nombre="Color raíz", precio=28000, precio_transfer=31200,
                     activo=True, es_comision=True, comision_pct=40, duracion_min=90)
    db.add(it); db.commit()
    api.post("/api/sueldos/trabajo-suelto", json={"empleado_id": e.id, "item_id": it.id, "fecha": f,
                                                   "minutos": 90})
    r = api.put("/api/sueldos/horas", json={"empleado_id": e.id, "fecha": f, "falta": True})
    assert r.status_code == 400 and "trabajos" in r.json()["detail"]


def test_sin_pagos_los_dias_arrancan_en_el_corte(db, api, monkeypatch):
    sabado = main.date(2026, 12, 5)
    monkeypatch.setattr(main, "hoy_argentina", lambda: sabado)
    db.add(models.Config(clave="sueldos_arranque", valor="2026-11-28")); db.commit()
    e = carla(db)
    r = api.get(f"/api/sueldos/pendiente?empleado_id={e.id}").json()
    fechas = [d["fecha"] for d in r["dias"]]
    assert fechas[0] == "2026-11-28" and "2026-12-04" in fechas
    assert r["inicio"] == "2026-11-28"
