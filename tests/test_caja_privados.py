"""Lo que el empleado ve de los egresos privados en su caja.

Por HTTP, como test_anulaciones: el rol sale de `usuario_actual`, y lo que se
mide es que el arqueo del empleado cierre con la plata que hay en el cajón sin
decirle qué fue cada privado.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import get_db
from main import app, fecha_hora_now_utc, usuario_actual

DUENO = {"usuario": "ivana", "rol": "dueno"}
EMPLEADO = {"usuario": "sofi", "rol": "empleado"}


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'prueba.db'}",
                           connect_args={"check_same_thread": False})
    models.Base.metadata.create_all(engine)
    sesion = sessionmaker(bind=engine, autoflush=False)()
    app.dependency_overrides[get_db] = lambda: (yield sesion)
    yield sesion
    app.dependency_overrides.clear()
    sesion.close()


def como(user):
    app.dependency_overrides[usuario_actual] = lambda: user
    return TestClient(app)


def egreso(db, tipo, monto, forma, privado, concepto=None):
    db.add(models.Egreso(tipo=tipo, concepto=concepto, monto=monto, forma_pago=forma, privado=privado,
                         fecha=fecha_hora_now_utc().replace(tzinfo=None)))
    db.commit()


@pytest.fixture
def dia(db):
    egreso(db, "Insumos", 5000, "Efectivo", False, "Algodón")
    egreso(db, "Alquiler", 100000, "Efectivo", True, "Diciembre")
    egreso(db, "Sueldo", 30000, "Efectivo", True, "Carla")
    egreso(db, "Sueldo", 40000, "Transferencia", True, "Carla")


def test_el_arqueo_del_empleado_cuenta_los_privados_en_efectivo(db, dia):
    duena = como(DUENO).get("/api/caja/dia").json()
    empleado = como(EMPLEADO).get("/api/caja/dia").json()
    assert empleado["efectivo_esperado"] == duena["efectivo_esperado"]
    assert empleado["egresos"] == duena["egresos"] == 175000


def test_el_empleado_los_ve_juntos_como_sueldo_uno_por_forma(db, dia):
    detalle = como(EMPLEADO).get("/api/caja/dia").json()["egresos_detalle"]
    juntos = sorted((e["forma_pago"], e["monto"]) for e in detalle if e["resumen"])
    assert juntos == [("Efectivo", 130000), ("Transferencia", 40000)]
    for e in detalle:
        if e["resumen"]:
            assert e["tipo"] == "Sueldo" and e["concepto"] is None and e["numero"] is None
            assert e["no_se_toca"] and not e["privado"]
    assert "Alquiler" not in {e["tipo"] for e in detalle}


def test_la_lista_de_facturar_tambien_los_junta(db, dia):
    es = como(EMPLEADO).get("/api/egresos/dia").json()
    assert sorted((e["tipo"], e["monto"]) for e in es) == [
        ("Insumos", 5000), ("Sueldo", 40000), ("Sueldo", 130000)]
    assert {e["concepto"] for e in es if e["resumen"]} == {None}


def test_la_duena_los_sigue_viendo_uno_por_uno(db, dia):
    detalle = como(DUENO).get("/api/caja/dia").json()["egresos_detalle"]
    assert len(detalle) == 4 and not any(e["resumen"] for e in detalle)
