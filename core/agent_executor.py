"""
Módulo de ejecución de tareas complejas mediante CLI de agentes (agy, claude, opencode).
Implementa Windows Job Objects con ctypes para terminación atómica sin procesos huérfanos,
drenado concurrente de pipes anti-deadlock, soporte multi-harness y ejecución paralela en segundo plano.
"""

import os
import sys
import time
import uuid
import shutil
import ctypes
from ctypes import wintypes
import subprocess
import threading
import logging
import re
import datetime
from typing import Union, Dict, Any, List, Optional, Callable

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMP_DIR = os.path.join(BASE_DIR, "temp")
os.makedirs(TEMP_DIR, exist_ok=True)

AGY_EXE = os.path.expanduser(r"~\AppData\Local\agy\bin\agy.exe")
if not os.path.exists(AGY_EXE):
    AGY_EXE = shutil.which("agy") or "agy.exe"

DEFAULT_WORKSPACE = os.path.expanduser(r"~\OneDrive\ANTIGRAVITY JC")
DEFAULT_HARNESS = os.getenv("DEFAULT_AGENT_HARNESS", "agy").strip().lower() or "agy"
MAX_PARALLEL_JOBS = max(1, int(os.getenv("MAX_PARALLEL_JOBS", "3")))

# Constantes de la API Win32
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryLimit", ctypes.c_size_t),
        ("PeakJobMemoryLimit", ctypes.c_size_t),
    ]


def _create_win32_job_object() -> int:
    """Crea un Job Object de Windows configurado con auto-terminación de hijos."""
    try:
        kernel32 = ctypes.windll.kernel32
        h_job = kernel32.CreateJobObjectW(None, None)
        if not h_job:
            return 0
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        success = kernel32.SetInformationJobObject(
            h_job,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not success:
            kernel32.CloseHandle(h_job)
            return 0
        return h_job
    except Exception as e:
        logger.warning(f"No se pudo crear Windows Job Object: {e}")
        return 0


def _assign_process_to_job(h_job: int, proc_handle: int) -> bool:
    """Asigna un proceso al Job Object."""
    if not h_job or not proc_handle:
        return False
    try:
        return bool(ctypes.windll.kernel32.AssignProcessToJobObject(h_job, int(proc_handle)))
    except Exception as e:
        logger.warning(f"Error asignando proceso al Job Object: {e}")
        return False


def _close_handle(handle: int):
    """Cierra un handle Win32 con seguridad."""
    if handle:
        try:
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass


# Concurrencia y estado de jobs
_STATE_LOCK = threading.Lock()
_SESSION_LOCKS: Dict[str, threading.Lock] = {}
_PARALLEL_SEMAPHORE = threading.Semaphore(MAX_PARALLEL_JOBS)

ACTIVE_JOB_HANDLES: List[int] = []
ACTIVE_PROCESSES: List[subprocess.Popen] = []
JOBS: Dict[str, Dict[str, Any]] = {}
_COMPLETION_NOTIFIER: Optional[Callable[[Dict[str, Any]], None]] = None

ANSI_ESCAPE_PATTERN = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\].*?(?:\x07|\x1B\\))")


def strip_ansi(text: str) -> str:
    """Elimina secuencias de control ANSI de una cadena."""
    if not text:
        return ""
    return ANSI_ESCAPE_PATTERN.sub("", text)


def _resolve_harness_binary(harness: str) -> Optional[str]:
    h = (harness or DEFAULT_HARNESS).strip().lower()
    if h == "agy":
        if os.path.exists(AGY_EXE):
            return AGY_EXE
        return shutil.which("agy")
    if h == "claude":
        return shutil.which("claude")
    if h == "opencode":
        return shutil.which("opencode")
    return None


def listar_harnesses_disponibles() -> Dict[str, Dict[str, Any]]:
    """Informa qué harnesses (agy, claude, opencode) están instalados en esta PC."""
    result = {}
    for h in ("agy", "claude", "opencode"):
        path = _resolve_harness_binary(h)
        result[h] = {
            "instalado": bool(path),
            "ruta": path or "",
            "por_defecto": (h == DEFAULT_HARNESS),
        }
    return result


def _build_harness_command(
    harness: str,
    exe_path: str,
    task_description: str,
    target_dir: str,
    conv_id: Optional[str] = None,
) -> List[str]:
    h = (harness or DEFAULT_HARNESS).strip().lower()
    if h == "claude":
        return [exe_path, "-p", task_description, "--permission-mode", "bypassPermissions", "--output-format", "text"]
    if h == "opencode":
        return [exe_path, "run", "--archived", "--auto", task_description]
    # Default: agy
    cmd = [
        exe_path,
        "-p", task_description,
        "--dangerously-skip-permissions",
        "--output-format", "text",
        "--model", "gemini-3.8-flash-low",
        "--effort", "low",
    ]
    if conv_id:
        cmd.extend(["--conversation", str(conv_id)])
    if target_dir:
        cmd.extend(["--add-dir", str(target_dir)])
    return cmd


def _get_session_lock(lock_key: str) -> threading.Lock:
    with _STATE_LOCK:
        if lock_key not in _SESSION_LOCKS:
            _SESSION_LOCKS[lock_key] = threading.Lock()
        return _SESSION_LOCKS[lock_key]


def set_completion_notifier(callback: Optional[Callable[[Dict[str, Any]], None]]):
    """Registra un callback invocado al finalizar una tarea paralela en segundo plano."""
    global _COMPLETION_NOTIFIER
    _COMPLETION_NOTIFIER = callback


def list_jobs(limit: int = 10) -> List[Dict[str, Any]]:
    """Devuelve la lista reciente de trabajos ejecutados o en curso."""
    with _STATE_LOCK:
        items = list(JOBS.values())
    items.sort(key=lambda j: j.get("started_at", ""), reverse=True)
    return [
        {
            "job_id": j["job_id"],
            "harness": j["harness"],
            "task": j["task"],
            "work_dir": j["work_dir"],
            "status": j["status"],
            "started_at": j["started_at"],
            "finished_at": j.get("finished_at"),
        }
        for j in items[:limit]
    ]


def cancel_job(job_id: str) -> bool:
    """Cancela atómicamente una tarea específica por su job_id sin detener las demás."""
    with _STATE_LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("status") != "running":
            return False
        job["status"] = "cancelled"
        h_job = job.get("h_job", 0)
        proc = job.get("proc")

    if h_job:
        _close_handle(h_job)
        with _STATE_LOCK:
            if h_job in ACTIVE_JOB_HANDLES:
                ACTIVE_JOB_HANDLES.remove(h_job)
    if proc:
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
    return True


def cancel_running_tasks() -> int:
    """Cancela inmediatamente todos los procesos CLI y Job Objects activos."""
    killed = 0
    with _STATE_LOCK:
        handles = list(ACTIVE_JOB_HANDLES)
        ACTIVE_JOB_HANDLES.clear()
        procs = list(ACTIVE_PROCESSES)
        ACTIVE_PROCESSES.clear()
        for j in JOBS.values():
            if j.get("status") == "running":
                j["status"] = "cancelled"

    for h_job in handles:
        _close_handle(h_job)
        killed += 1

    for proc in procs:
        try:
            if proc.poll() is None:
                proc.kill()
                killed += 1
        except Exception:
            pass

    try:
        import psutil
        for p in psutil.process_iter(["name", "cmdline"]):
            try:
                name = (p.info.get("name") or "").lower()
                if name in ("agy.exe", "claude.exe", "opencode.exe"):
                    p.kill()
                    killed += 1
            except Exception:
                pass
    except Exception:
        pass

    return killed


def _run_harness_process(
    task_description: str,
    target_dir: str,
    harness: str,
    exe_path: str,
    conv_id: Optional[str],
    timeout_seconds: int,
    job_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Ejecuta el proceso CLI bajo Windows Job Object y semáforo paralelo."""
    cmd = _build_harness_command(harness, exe_path, task_description, target_dir, conv_id=conv_id)
    session_key = f"{harness}:{conv_id or target_dir}"
    session_lock = _get_session_lock(session_key)

    h_job = 0
    proc = None
    output_text = ""
    generated_files: List[str] = []
    status = "done"

    with _PARALLEL_SEMAPHORE:
        with session_lock:
            try:
                logger.info(f"[{job_id or 'sync'}] Despachando tarea ({harness}) en '{target_dir}'...")
                h_job = _create_win32_job_object()
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=target_dir,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
                with _STATE_LOCK:
                    ACTIVE_PROCESSES.append(proc)
                    if h_job and hasattr(proc, "_handle"):
                        _assign_process_to_job(h_job, proc._handle)
                        ACTIVE_JOB_HANDLES.append(h_job)
                    if job_id and job_id in JOBS:
                        JOBS[job_id]["h_job"] = h_job
                        JOBS[job_id]["proc"] = proc

                stdout_chunks: List[str] = []
                stderr_chunks: List[str] = []

                def read_pipe(pipe, collector):
                    try:
                        for chunk in iter(lambda: pipe.read(4096), ""):
                            if not chunk:
                                break
                            collector.append(chunk)
                    except Exception:
                        pass
                    finally:
                        try:
                            pipe.close()
                        except Exception:
                            pass

                t_out = threading.Thread(target=read_pipe, args=(proc.stdout, stdout_chunks), daemon=True)
                t_err = threading.Thread(target=read_pipe, args=(proc.stderr, stderr_chunks), daemon=True)
                t_out.start()
                t_err.start()

                start_time = time.time()
                while time.time() - start_time < timeout_seconds:
                    if proc.poll() is not None:
                        break
                    if job_id and JOBS.get(job_id, {}).get("status") == "cancelled":
                        break
                    time.sleep(0.4)

                if job_id and JOBS.get(job_id, {}).get("status") == "cancelled":
                    status = "cancelled"
                    output_text = "🛑 Tarea cancelada por el usuario."
                elif proc.poll() is None:
                    status = "error"
                    _close_handle(h_job)
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    output_text = f"⚠️ La tarea ({harness}) excedió el límite de {timeout_seconds} segundos y fue detenida."
                else:
                    t_out.join(timeout=2.0)
                    t_err.join(timeout=2.0)
                    clean_out = strip_ansi("".join(stdout_chunks).strip())
                    clean_err = strip_ansi("".join(stderr_chunks).strip())
                    output_text = clean_out or clean_err or f"Tarea completada exitosamente por {harness}."
            except Exception as e:
                status = "error"
                logger.error(f"Error ejecutando {harness}: {e}")
                output_text = f"⚠️ Error al ejecutar {harness}: {e}"
            finally:
                with _STATE_LOCK:
                    if h_job:
                        _close_handle(h_job)
                        if h_job in ACTIVE_JOB_HANDLES:
                            ACTIVE_JOB_HANDLES.remove(h_job)
                    if proc and proc in ACTIVE_PROCESSES:
                        ACTIVE_PROCESSES.remove(proc)

    if len(output_text) > 8000:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        temp_file = os.path.join(TEMP_DIR, f"resultado_{harness}_{ts}.md")
        try:
            with open(temp_file, "w", encoding="utf-8") as f:
                f.write(output_text)
            generated_files.append(temp_file)
            output_text = (
                output_text[:3500]
                + f"\n\n... [Respuesta extensa truncada. Resultado completo adjunto en {os.path.basename(temp_file)}]"
            )
        except Exception:
            output_text = output_text[:3500]

    return {"status": status, "text": output_text, "files": generated_files}


def execute_autonomous_task(
    task_description: str,
    work_dir: str = None,
    conversation_id: str = None,
    timeout_seconds: int = 120,
    return_dict: bool = False,
    harness: str = None,
) -> Union[str, Dict[str, Any]]:
    """Ejecuta una tarea síncrona en el harness elegido (retrocompatible)."""
    h_name = (harness or DEFAULT_HARNESS).strip().lower()
    exe_path = _resolve_harness_binary(h_name)
    if not exe_path:
        msg = f"⚠️ El harness '{h_name}' no está instalado en esta PC. Disponibles: agy."
        return {"text": msg, "files": []} if return_dict else msg

    target_dir = work_dir or DEFAULT_WORKSPACE
    if not os.path.exists(target_dir):
        target_dir = os.getcwd()

    conv_id = conversation_id
    if h_name == "agy" and not conv_id:
        try:
            import project_manager
            _, resolved_dir, conv_id = project_manager.resolve_project_session(task_description)
            if not work_dir and resolved_dir and os.path.exists(resolved_dir):
                target_dir = resolved_dir
        except Exception as e:
            logger.warning(f"No se pudo resolver proyecto desde project_manager: {e}")

    res = _run_harness_process(task_description, target_dir, h_name, exe_path, conv_id, timeout_seconds)
    if return_dict:
        return {"text": res["text"], "files": res["files"]}
    return res["text"]


def launch_background_task(
    task_description: str,
    work_dir: str = None,
    harness: str = None,
    timeout_seconds: int = 300,
) -> Dict[str, Any]:
    """Lanza una tarea en segundo plano (permite ejecuciones paralelas) y notifica al terminar."""
    h_name = (harness or DEFAULT_HARNESS).strip().lower()
    exe_path = _resolve_harness_binary(h_name)
    if not exe_path:
        return {
            "ok": False,
            "error": f"El harness '{h_name}' no está instalado todavía en esta PC. Instala su CLI o usa 'agy'.",
        }

    target_dir = work_dir or DEFAULT_WORKSPACE
    if not os.path.exists(target_dir):
        target_dir = os.getcwd()

    conv_id = None
    if h_name == "agy":
        try:
            import project_manager
            _, resolved_dir, conv_id = project_manager.resolve_project_session(task_description)
            if not work_dir and resolved_dir and os.path.exists(resolved_dir):
                target_dir = resolved_dir
        except Exception:
            pass

    job_id = f"job_{uuid.uuid4().hex[:6]}"
    job_entry = {
        "job_id": job_id,
        "harness": h_name,
        "task": task_description,
        "work_dir": target_dir,
        "status": "running",
        "started_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": None,
        "h_job": 0,
        "proc": None,
        "result_text": "",
        "files": [],
    }
    with _STATE_LOCK:
        JOBS[job_id] = job_entry

    def _worker():
        res = _run_harness_process(
            task_description, target_dir, h_name, exe_path, conv_id, timeout_seconds, job_id=job_id
        )
        with _STATE_LOCK:
            job_entry["status"] = res["status"]
            job_entry["result_text"] = res["text"]
            job_entry["files"] = res["files"]
            job_entry["finished_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            snapshot = dict(job_entry)
        if _COMPLETION_NOTIFIER:
            try:
                _COMPLETION_NOTIFIER(snapshot)
            except Exception as ne:
                logger.error(f"Error notificando fin de job {job_id}: {ne}")

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "job_id": job_id, "harness": h_name, "work_dir": target_dir}
