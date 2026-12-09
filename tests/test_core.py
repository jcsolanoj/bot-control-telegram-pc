"""Pruebas unitarias para bot-control-telegram-pc."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

CORE_DIR = str(Path(__file__).resolve().parent.parent / "core")
if CORE_DIR not in sys.path:
    sys.path.insert(0, CORE_DIR)

from telegram_formatter import clean_markdown_for_telegram, split_long_message, strip_all_markdown
from memory_manager import get_default_profile
from project_manager import make_clean_slug


def test_telegram_formatter_preserves_code_and_escapes_html():
    raw = "## Título\n- item **negrita**\nCódigo: `2**3 + a < b`"
    out = clean_markdown_for_telegram(raw)
    assert "<b>Título</b>" in out
    assert "• item <b>negrita</b>" in out
    assert "<code>2**3 + a &lt; b</code>" in out
    assert strip_all_markdown("<b>Hola</b> **mundo**") == "Hola mundo"


def test_split_long_message():
    long_text = "\n\n".join(["Párrafo " + ("x" * 200) for _ in range(30)])
    chunks = split_long_message(long_text, max_length=1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)


def test_default_profile_has_no_personal_pii(monkeypatch):
    monkeypatch.setenv("USER_NAME", "Tester")
    profile = get_default_profile()
    assert profile["usuario"]["nombre"] == "Tester"
    assert profile["usuario"]["institucion"] == ""


def test_project_slug_generation():
    assert make_clean_slug("Mi Proyecto de Prueba") == "mi_proyecto_prueba"


def test_is_safe_attachment_path(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "12345")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy_key")
    from agent_engine import _is_safe_attachment_path

    assert _is_safe_attachment_path(os.path.join(CORE_DIR, ".env")) is False
    assert _is_safe_attachment_path(os.path.join(CORE_DIR, "bot.py")) is False
    assert _is_safe_attachment_path(os.path.join(CORE_DIR, "temp", "captura.png")) is True
    assert _is_safe_attachment_path(os.path.expanduser("~/Documents/archivo.pdf")) is True


def test_scheduler_once_daily_interval_no_duplicates(tmp_path):
    from datetime import datetime
    import scheduler_manager as sm

    sched_file = str(tmp_path / "sched.json")
    now = datetime(2026, 12, 8, 10, 0)

    t1 = sm.programar_tarea("Test Once", "once", "Hola", fecha_hora="2026-12-08 10:05", schedule_file=sched_file, now=now)
    assert t1["next_run_at"] == "2026-12-08 10:05"

    # Antes de la hora no debe disparar
    assert sm.obtener_tareas_vencidas(now=datetime(2026, 12, 8, 10, 4), schedule_file=sched_file) == []
    # En la hora exacta dispara una vez y se desactiva
    due1 = sm.obtener_tareas_vencidas(now=datetime(2026, 12, 8, 10, 5), schedule_file=sched_file)
    assert len(due1) == 1
    assert sm.obtener_tareas_vencidas(now=datetime(2026, 12, 8, 10, 5), schedule_file=sched_file) == []

    # Toggle y delete
    t2 = sm.programar_tarea("Test Daily", "daily", "Check", hora="08:00", schedule_file=sched_file, now=now)
    ok_tog, _ = sm.alternar_tarea_programada(t2["id"], schedule_file=sched_file)
    assert ok_tog is True
    ok_del, _ = sm.eliminar_tarea_programada(t2["id"], schedule_file=sched_file)
    assert ok_del is True


def test_agent_executor_harnesses_and_cancel():
    import agent_executor as ae
    harnesses = ae.listar_harnesses_disponibles()
    assert set(harnesses.keys()) == {"agy", "claude", "opencode"}
    bad = ae.launch_background_task("hola", harness="harness_inexistente")
    assert bad["ok"] is False
    assert ae.cancel_job("job_no_existe") is False


def test_web_automator_profile_and_no_submit_without_confirm(monkeypatch):
    import web_automator as wa
    p_def = wa.resolver_perfil_chrome("personal")
    assert p_def.endswith("chrome_bot_profile")

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "12345")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy_key")
    import agent_engine as ae

    captured = {}

    def fake_prep(url, campos, boton_enviar="Enviar", perfil="personal", enviar=False):
        captured["enviar"] = enviar
        return {
            "success": True,
            "title": "Form Demo",
            "cuenta_google": "user@example.com",
            "resumen_campos": ["• Nombre: OK (Ana)"],
            "screenshot": "",
            "enviado": enviar,
        }

    monkeypatch.setattr(wa, "preparar_o_enviar_formulario", fake_prep)
    res = ae.preparar_formulario_web("https://forms.gle/demo", '{"Nombre": "Ana"}', confirmado=False)
    assert captured["enviar"] is False
    assert "[CONFIRMACION_REQUERIDA:" in res
