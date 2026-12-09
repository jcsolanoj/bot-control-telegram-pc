# Bot Control Telegram PC — Harness & Architecture Rules

## Arquitectura
- `core/bot.py` -> `core/agent_engine.py` (ReAct / Gemini + fallback Lite) -> módulos:
  - `core/agent_executor.py`: ejecución multi-harness (`agy`, `claude`, `opencode`) y jobs paralelos.
  - `core/web_automator.py`: formularios Playwright con captura y confirmación obligatoria.
  - `core/memory_manager.py`, `core/project_manager.py`, `core/scheduler_manager.py`, `core/google_workspace.py`, `core/gemini_cli_tools.py`, `core/usage_tracker.py`, `core/telegram_formatter.py`.

## Archivos sensibles (PROHIBIDO modificar, imprimir o subir a Git)
- `.env`, `user_profile.json`, `chat_history.json`, `token_google.json`, `credentials_google.json`, `scheduled_tasks.json`, `usage_stats.json`.
- Nunca registrar ni imprimir PINs de firma electrónica ni secretos OAuth/TOTP.

## Invariantes críticos
- **Aislamiento de procesos:** NO romper `Windows Job Objects` (`CreateJobObjectW` / `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) en `core/agent_executor.py`.
- **Perfiles Chrome:** usar SOLO `~/.gemini/chrome_bot_profile` y `~/.gemini/chrome_bot_profile_secundario`; nunca automatizar el perfil Chrome diario del usuario.
- **Seguridad y privacidad:** mantener confirmación por botones en acciones sensibles/formularios y cero PII en este repositorio público.
