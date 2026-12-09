"""
Módulo genérico de automatización web con Playwright conectado a perfiles persistentes de Chrome.
Incluye soporte multi-perfil (`personal` vs `unl`/`secundario`), inspección de formularios
(Google Forms y HTML estándar), relleno seguro y confirmación previa por captura de pantalla.
"""

import os
import re
import time
import logging
import threading
from typing import Dict, Any, List
from playwright.sync_api import sync_playwright

logger = logging.getLogger("WebAutomator")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMP_DIR = os.path.join(BASE_DIR, "temp")
os.makedirs(TEMP_DIR, exist_ok=True)
USER_HOME = os.path.expanduser("~")

CHROME_PROFILES = {
    "personal": os.path.join(USER_HOME, ".gemini", "chrome_bot_profile"),
    "default": os.path.join(USER_HOME, ".gemini", "chrome_bot_profile"),
    "gmail": os.path.join(USER_HOME, ".gemini", "chrome_bot_profile"),
    "secundario_1": os.path.join(USER_HOME, ".gemini", "chrome_bot_profile_secundario"),
    "secundario_2": os.path.join(USER_HOME, ".gemini", "chrome_bot_profile_secundario"),
    "secundario": os.path.join(USER_HOME, ".gemini", "chrome_bot_profile_secundario"),
}

_LOCKS_GUARD = threading.Lock()
_PROFILE_LOCKS: Dict[str, threading.Lock] = {}


def resolver_perfil_chrome(perfil: str = "personal") -> str:
    """Resuelve y crea si hace falta el directorio de perfil persistente de Chrome."""
    key = (perfil or "personal").strip().lower()
    path = CHROME_PROFILES.get(key)
    if not path:
        safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", key).strip("_") or "default"
        path = os.path.join(USER_HOME, ".gemini", f"chrome_bot_profile_{safe_slug}")
    os.makedirs(path, exist_ok=True)
    return path


def _get_profile_lock(profile_dir: str) -> threading.Lock:
    with _LOCKS_GUARD:
        if profile_dir not in _PROFILE_LOCKS:
            _PROFILE_LOCKS[profile_dir] = threading.Lock()
        return _PROFILE_LOCKS[profile_dir]


def _launch_persistent_page(p, profile_dir: str):
    """Lanza Chrome persistente reutilizando el perfil indicado sin tocar el Chrome personal."""
    launch_kwargs = {
        "user_data_dir": profile_dir,
        "headless": True,
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "ignore_default_args": ["--enable-automation"],
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    try:
        browser = p.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
    except Exception:
        browser = p.chromium.launch_persistent_context(**launch_kwargs)
    page = browser.pages[0] if browser.pages else browser.new_page()
    return browser, page


def _detectar_cuenta_google_en_pagina(page) -> str:
    """Detecta la cuenta de Google visible en la cabecera (ej. Google Forms) o [data-email]."""
    try:
        email = page.evaluate("""() => {
            const el = document.querySelector('[data-email]');
            if (el && el.getAttribute('data-email')) return el.getAttribute('data-email');
            const bodyText = (document.body && document.body.innerText) ? document.body.innerText.slice(0, 1200) : '';
            const m = bodyText.match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}/);
            return m ? m[0] : '';
        }""")
        return (email or "").strip()
    except Exception:
        return ""


def _extraer_campos_formulario(page) -> List[Dict[str, Any]]:
    """Extrae preguntas de Google Forms o campos estándar HTML (input/textarea/select)."""
    try:
        return page.evaluate("""() => {
            const fields = [];
            const gItems = document.querySelectorAll('div[role="listitem"]');
            if (gItems.length > 0) {
                gItems.forEach((item, idx) => {
                    const heading = item.querySelector('[role="heading"]');
                    const title = heading ? heading.innerText.trim() : item.innerText.split('\\n')[0].trim();
                    if (!title) return;
                    const radios = Array.from(item.querySelectorAll('[role="radio"]'))
                        .map(r => (r.getAttribute('aria-label') || r.innerText || '').trim()).filter(Boolean);
                    const checks = Array.from(item.querySelectorAll('[role="checkbox"]'))
                        .map(c => (c.getAttribute('aria-label') || c.innerText || '').trim()).filter(Boolean);
                    const hasText = Boolean(item.querySelector('input[type="text"], input[type="email"], input[type="date"], textarea'));
                    let tipo = 'texto';
                    let opciones = [];
                    if (radios.length > 0) { tipo = 'opcion_unica'; opciones = radios; }
                    else if (checks.length > 0) { tipo = 'casillas'; opciones = checks; }
                    else if (!hasText && item.querySelector('[role="listbox"]')) { tipo = 'desplegable'; }
                    fields.push({ index: idx + 1, pregunta: title, tipo, opciones });
                });
                return fields;
            }
            const inputs = document.querySelectorAll('input:not([type="hidden"]), textarea, select');
            inputs.forEach((el, idx) => {
                let label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || el.id || '';
                if (el.id) {
                    const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                    if (lbl) label = lbl.innerText.trim();
                }
                fields.push({
                    index: idx + 1,
                    pregunta: label.trim() || `Campo_${idx + 1}`,
                    tipo: el.tagName.toLowerCase() === 'select' ? 'select' : (el.type || 'text'),
                    opciones: [],
                });
            });
            return fields;
        }""") or []
    except Exception:
        return []


def _rellenar_campos_en_pagina(page, campos: Dict[str, Any]) -> List[str]:
    """Rellena preguntas de Google Forms o campos HTML estándar."""
    resultados = []
    for clave, valor in (campos or {}).items():
        key_str = str(clave).strip()
        val_str = str(valor).strip()
        ok_campo = False

        # 1. Intentar bloque de pregunta en Google Forms
        try:
            g_block = page.locator("div[role='listitem']").filter(has_text=key_str).first
            if g_block.count() > 0 and g_block.is_visible(timeout=2000):
                radio = g_block.locator(f"[role='radio'][aria-label*='{val_str}' i], [role='radio']:has-text('{val_str}')").first
                if radio.count() > 0:
                    radio.click()
                    ok_campo = True
                else:
                    chk = g_block.locator(f"[role='checkbox'][aria-label*='{val_str}' i], [role='checkbox']:has-text('{val_str}')").first
                    if chk.count() > 0:
                        chk.click()
                        ok_campo = True
                    else:
                        txt_in = g_block.locator("input:not([type='hidden']), textarea").first
                        if txt_in.count() > 0:
                            txt_in.fill(val_str)
                            ok_campo = True
        except Exception:
            pass

        # 2. Intentar selector directo / label / placeholder / name en HTML estándar
        if not ok_campo:
            for locator_fn in (
                lambda: page.locator(key_str).first,
                lambda: page.get_by_label(key_str, exact=False).first,
                lambda: page.get_by_placeholder(key_str, exact=False).first,
                lambda: page.locator(f"input[name*='{key_str}' i], textarea[name*='{key_str}' i]").first,
            ):
                try:
                    loc = locator_fn()
                    if loc.count() > 0 and loc.is_visible(timeout=1500):
                        tag = (loc.evaluate("el => el.tagName.toLowerCase()") or "")
                        if tag == "select":
                            loc.select_option(label=val_str)
                        else:
                            loc.fill(val_str)
                        ok_campo = True
                        break
                except Exception:
                    continue

        resultados.append(f"• {key_str}: {'OK (' + val_str + ')' if ok_campo else 'NO_ENCONTRADO'}")
    return resultados


def inspeccionar_formulario_web(url: str, perfil: str = "personal") -> Dict[str, Any]:
    """Abre un formulario web en Chrome persistente, extrae sus campos y toma una captura completa."""
    profile_dir = resolver_perfil_chrome(perfil)
    lock = _get_profile_lock(profile_dir)
    ts = int(time.time())
    screenshot_path = os.path.join(TEMP_DIR, f"form_inspect_{ts}.png")

    with lock:
        try:
            with sync_playwright() as p:
                browser, page = _launch_persistent_page(p, profile_dir)
                try:
                    page.goto(url, timeout=45000, wait_until="domcontentloaded")
                    page.wait_for_timeout(3000)
                    current_url = page.url
                    title = page.title()
                    requiere_login = "accounts.google.com" in current_url.lower()
                    cuenta_google = _detectar_cuenta_google_en_pagina(page)
                    campos = [] if requiere_login else _extraer_campos_formulario(page)
                    page.screenshot(path=screenshot_path, full_page=True)
                    return {
                        "success": True,
                        "url": current_url,
                        "title": title,
                        "perfil": perfil,
                        "cuenta_google": cuenta_google,
                        "requiere_login": requiere_login,
                        "campos": campos,
                        "screenshot": screenshot_path,
                        "error": "",
                    }
                finally:
                    browser.close()
        except Exception as e:
            return {
                "success": False,
                "url": url,
                "title": "",
                "perfil": perfil,
                "cuenta_google": "",
                "requiere_login": False,
                "campos": [],
                "screenshot": "",
                "error": str(e),
            }


def preparar_o_enviar_formulario(
    url: str,
    campos: Dict[str, Any],
    boton_enviar: str = "Enviar",
    perfil: str = "personal",
    enviar: bool = False,
) -> Dict[str, Any]:
    """Rellena un formulario web. Si enviar=False solo genera vista previa y captura; si enviar=True pulsa enviar."""
    profile_dir = resolver_perfil_chrome(perfil)
    lock = _get_profile_lock(profile_dir)
    ts = int(time.time())
    prefix = "form_sent" if enviar else "form_preview"
    screenshot_path = os.path.join(TEMP_DIR, f"{prefix}_{ts}.png")

    with lock:
        try:
            with sync_playwright() as p:
                browser, page = _launch_persistent_page(p, profile_dir)
                try:
                    page.goto(url, timeout=45000, wait_until="domcontentloaded")
                    page.wait_for_timeout(3000)
                    current_url = page.url
                    title = page.title()
                    if "accounts.google.com" in current_url.lower():
                        page.screenshot(path=screenshot_path, full_page=True)
                        return {
                            "success": False,
                            "requiere_login": True,
                            "cuenta_google": "",
                            "title": title,
                            "resumen_campos": [],
                            "enviado": False,
                            "screenshot": screenshot_path,
                            "error": f"El formulario exige iniciar sesión en Google en el perfil '{perfil}'.",
                        }

                    cuenta_google = _detectar_cuenta_google_en_pagina(page)
                    resumen_campos = _rellenar_campos_en_pagina(page, campos)
                    page.wait_for_timeout(800)

                    enviado = False
                    if enviar:
                        btn_text = (boton_enviar or "Enviar").strip()
                        clicked = False
                        for sel in (
                            f"div[role='button']:has-text('{btn_text}')",
                            f"button:has-text('{btn_text}')",
                            "input[type='submit']",
                            "div[role='button']:has-text('Enviar')",
                            "div[role='button']:has-text('Submit')",
                            "button[type='submit']",
                        ):
                            try:
                                btn = page.locator(sel).first
                                if btn.count() > 0 and btn.is_visible(timeout=2000):
                                    btn.click()
                                    clicked = True
                                    break
                            except Exception:
                                continue
                        if not clicked:
                            page.screenshot(path=screenshot_path, full_page=True)
                            return {
                                "success": False,
                                "requiere_login": False,
                                "cuenta_google": cuenta_google,
                                "title": title,
                                "resumen_campos": resumen_campos,
                                "enviado": False,
                                "screenshot": screenshot_path,
                                "error": f"No se encontró el botón de envío '{btn_text}'.",
                            }
                        page.wait_for_timeout(3000)
                        enviado = True

                    page.screenshot(path=screenshot_path, full_page=True)
                    return {
                        "success": True,
                        "requiere_login": False,
                        "cuenta_google": cuenta_google,
                        "title": title,
                        "url": page.url,
                        "resumen_campos": resumen_campos,
                        "enviado": enviado,
                        "screenshot": screenshot_path,
                        "error": "",
                    }
                finally:
                    browser.close()
        except Exception as e:
            return {
                "success": False,
                "requiere_login": False,
                "cuenta_google": "",
                "title": "",
                "resumen_campos": [],
                "enviado": False,
                "screenshot": "",
                "error": str(e),
            }
