"""
Scheduler ligero en Python puro (asyncio + JSON) para tareas programadas y recordatorios.
No requiere dependencias externas y no dispara tareas atrasadas si la PC estuvo apagada.
"""

import os
import json
import uuid
import asyncio
import logging
import threading
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger("SchedulerManager")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEDULE_FILE = os.path.join(BASE_DIR, "scheduled_tasks.json")
_SCHEDULE_LOCK = threading.Lock()

WEEKDAY_MAP = {
    "mon": 0, "lun": 0, "lunes": 0,
    "tue": 1, "mar": 1, "martes": 1,
    "wed": 2, "mie": 2, "mié": 2, "miercoles": 2, "miércoles": 2,
    "thu": 3, "jue": 3, "jueves": 3,
    "fri": 4, "vie": 4, "viernes": 4,
    "sat": 5, "sab": 5, "sáb": 5, "sabado": 5, "sábado": 5,
    "sun": 6, "dom": 6, "domingo": 6,
}


def _load_tasks(schedule_file: str = SCHEDULE_FILE) -> List[Dict[str, Any]]:
    if not os.path.exists(schedule_file):
        return []
    try:
        with open(schedule_file, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception as e:
        logger.warning(f"Error leyendo {schedule_file}: {e}")
        return []


def _save_tasks(tasks: List[Dict[str, Any]], schedule_file: str = SCHEDULE_FILE):
    try:
        with open(schedule_file, "w", encoding="utf-8") as f:
            json.dump(tasks, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error(f"Error guardando {schedule_file}: {e}")


def calcular_proxima_ejecucion(task: Dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    """Calcula el próximo timestamp 'YYYY-MM-DD HH:MM' para una tarea activa."""
    if not task.get("activa", True):
        return None
    ref = (now or datetime.now()).replace(second=0, microsecond=0)
    tipo = (task.get("tipo_horario") or "once").strip().lower()

    if tipo == "once":
        raw_dt = (task.get("fecha_hora") or "").strip()
        if raw_dt:
            try:
                dt = datetime.strptime(raw_dt[:16], "%Y-%m-%d %H:%M")
                return dt.strftime("%Y-%m-%d %H:%M")
            except ValueError:
                pass
        hora = (task.get("hora") or "").strip()
        if hora and ":" in hora:
            hh, mm = map(int, hora.split(":")[:2])
            cand = ref.replace(hour=hh, minute=mm)
            if cand <= ref:
                cand += timedelta(days=1)
            return cand.strftime("%Y-%m-%d %H:%M")
        return (ref + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")

    if tipo == "interval":
        mins = max(1, int(task.get("cada_minutos") or 60))
        return (ref + timedelta(minutes=mins)).strftime("%Y-%m-%d %H:%M")

    # daily (con soporte opcional de dias_semana)
    hora = (task.get("hora") or "09:00").strip()
    try:
        hh, mm = map(int, hora.split(":")[:2])
    except Exception:
        hh, mm = 9, 0

    dias = task.get("dias_semana") or []
    allowed_wd = {WEEKDAY_MAP[d.lower()] for d in dias if isinstance(d, str) and d.lower() in WEEKDAY_MAP}

    for offset in range(0, 8):
        cand = (ref + timedelta(days=offset)).replace(hour=hh, minute=mm)
        if cand <= ref:
            continue
        if allowed_wd and cand.weekday() not in allowed_wd:
            continue
        return cand.strftime("%Y-%m-%d %H:%M")
    return None


def programar_tarea(
    nombre: str,
    tipo_horario: str,
    contenido: str,
    tipo_accion: str = "reminder",
    hora: str = "",
    fecha_hora: str = "",
    cada_minutos: int = 0,
    dias_semana: Optional[List[str]] = None,
    schedule_file: str = SCHEDULE_FILE,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Crea y persiste una nueva tarea programada."""
    tipo = (tipo_horario or "once").strip().lower()
    if tipo not in ("once", "daily", "interval"):
        tipo = "once"
    accion = (tipo_accion or "reminder").strip().lower()
    if accion not in ("reminder", "agent_prompt"):
        accion = "reminder"

    task = {
        "id": f"sch_{uuid.uuid4().hex[:6]}",
        "nombre": (nombre or contenido[:40]).strip(),
        "tipo_horario": tipo,
        "hora": (hora or "").strip(),
        "fecha_hora": (fecha_hora or "").strip(),
        "dias_semana": dias_semana or [],
        "cada_minutos": int(cada_minutos or 0),
        "tipo_accion": accion,
        "contenido": contenido.strip(),
        "activa": True,
        "last_run_at": None,
        "next_run_at": None,
    }
    task["next_run_at"] = calcular_proxima_ejecucion(task, now=now)

    with _SCHEDULE_LOCK:
        tasks = _load_tasks(schedule_file)
        tasks.append(task)
        _save_tasks(tasks, schedule_file)
    return task


def listar_tareas_programadas(schedule_file: str = SCHEDULE_FILE) -> List[Dict[str, Any]]:
    with _SCHEDULE_LOCK:
        return _load_tasks(schedule_file)


def alternar_tarea_programada(task_id: str, schedule_file: str = SCHEDULE_FILE) -> Tuple[bool, str]:
    with _SCHEDULE_LOCK:
        tasks = _load_tasks(schedule_file)
        for t in tasks:
            if t.get("id") == task_id:
                t["activa"] = not bool(t.get("activa", True))
                t["next_run_at"] = calcular_proxima_ejecucion(t) if t["activa"] else None
                _save_tasks(tasks, schedule_file)
                estado = "activada" if t["activa"] else "pausada"
                return True, f"Tarea '{t['nombre']}' {estado}."
    return False, f"No se encontró la tarea '{task_id}'."


def eliminar_tarea_programada(task_id: str, schedule_file: str = SCHEDULE_FILE) -> Tuple[bool, str]:
    with _SCHEDULE_LOCK:
        tasks = _load_tasks(schedule_file)
        nuevas = [t for t in tasks if t.get("id") != task_id]
        if len(nuevas) == len(tasks):
            return False, f"No se encontró la tarea '{task_id}'."
        _save_tasks(nuevas, schedule_file)
        return True, f"Tarea '{task_id}' eliminada."


def obtener_tareas_vencidas(
    now: Optional[datetime] = None,
    schedule_file: str = SCHEDULE_FILE,
) -> List[Dict[str, Any]]:
    """Devuelve tareas cuya ejecución corresponde ahora, actualizando next_run_at para evitar duplicados."""
    ref = (now or datetime.now()).replace(second=0, microsecond=0)
    ref_str = ref.strftime("%Y-%m-%d %H:%M")
    due: List[Dict[str, Any]] = []

    with _SCHEDULE_LOCK:
        tasks = _load_tasks(schedule_file)
        changed = False
        for t in tasks:
            if not t.get("activa", True):
                continue
            nxt = t.get("next_run_at")
            if not nxt:
                continue
            try:
                nxt_dt = datetime.strptime(nxt[:16], "%Y-%m-%d %H:%M")
            except ValueError:
                continue

            if nxt_dt <= ref:
                # Evitar disparo doble dentro del mismo minuto
                if t.get("last_run_at") == ref_str:
                    continue

                diff_min = (ref - nxt_dt).total_seconds() / 60.0
                t["last_run_at"] = ref_str
                if t.get("tipo_horario") == "once":
                    t["activa"] = False
                    t["next_run_at"] = None
                    if diff_min <= 15:
                        due.append(dict(t))
                else:
                    # Si la PC estuvo apagada >15 min, saltar ejecuciones viejas y reprogramar la siguiente
                    t["next_run_at"] = calcular_proxima_ejecucion(t, now=ref)
                    if diff_min <= 15:
                        due.append(dict(t))
                changed = True

        if changed:
            _save_tasks(tasks, schedule_file)
    return due


async def scheduler_loop(
    bot_instance,
    chat_id: int,
    run_agent_fn,
    send_confirmation_fn=None,
    send_files_fn=None,
    poll_seconds: int = 20,
):
    """Bucle ligero en asyncio que revisa tareas programadas mientras el bot está encendido."""
    logger.info("Scheduler ligero iniciado (revisión cada %ss).", poll_seconds)
    while True:
        try:
            due_tasks = obtener_tareas_vencidas()
            for t in due_tasks:
                if t.get("tipo_accion") == "reminder":
                    await bot_instance.send_message(
                        chat_id=chat_id,
                        text=f"⏰ <b>Recordatorio programado:</b>\n{t.get('contenido', t.get('nombre'))}",
                        parse_mode="HTML",
                    )
                else:
                    await bot_instance.send_message(
                        chat_id=chat_id,
                        text=f"🤖 <b>Ejecutando tarea programada:</b> <i>{t.get('nombre')}</i>",
                        parse_mode="HTML",
                    )
                    res = await asyncio.to_thread(run_agent_fn, t.get("contenido", ""))
                    reply_text = res.get("text", "Tarea programada completada.")
                    pending_conf = res.get("pending_confirmation")
                    if pending_conf and send_confirmation_fn:
                        await send_confirmation_fn(chat_id, pending_conf)
                    else:
                        await bot_instance.send_message(
                            chat_id=chat_id,
                            text=f"📅 <b>Resultado ({t.get('nombre')}):</b>\n{reply_text[:3800]}",
                        )
                    files = res.get("files", [])
                    if files and send_files_fn:
                        await send_files_fn(chat_id, files)
        except asyncio.CancelledError:
            logger.info("Scheduler detenido limpiamente.")
            break
        except Exception as e:
            logger.error(f"Error en ciclo del scheduler: {e}")

        await asyncio.sleep(poll_seconds)
