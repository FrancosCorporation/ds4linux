# Evidências | ds4linux

Testes, medições, resultados e incidentes.

## Consolidado em 22/12/2026

Extraído dos documentos soltos do projeto; a origem está entre parênteses. Os originais estão em `.quarentena/2026-12-22/ds4linux/` e no histórico do git. Datas e estados são os da época de cada documento.

- 245 testes passaram (`QT_QPA_PLATFORM=offscreen /tmp/ds4linux-ci-lock-venv/bin/python -m unittest discover -s tests -v`), exit 0 (2026-10-14).
- 249 testes passaram (`QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -q`), exit 0 (2026-10-14).
- 200 testes passaram (`QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -q`), exit 0 após teardown explícito de widgets (2026-10-14).
- 178 testes aprovados, mas processo sofreu segfault no encerramento (código 139) (2026-10-14).
- 37 testes direcionados passaram com cobertura para mapeamento, remoção, macros, opostos, HAT, HIDRAW, EV_KEY repeat e colisão de destino (2026-10-14).
- 59 testes direcionados deste lote: 59 OK; Ruff OK (2026-10-14).
- 77 regressões D-pad, mapper, perfil, macros, lifecycle e GUI passaram antes da correção de teardown Qt (2026-10-14).
- Ruff, sintaxe dos launchers, diff check, audit de dependências e build do wheel final passaram (2026-10-14).
- Wheel 1.4.0 reconstruído em `/dev/shm` após falha de quota no `/tmp` (2026-10-14).
- Suíte final: 245 testes, exit 0 (2026-10-14).
- 250 testes passaram. Ruff, `bash -n`, udev verify, desktop-file validate, e diff check passed (2026-10-14).
- Virtualenv Python 3.12.14 em `/tmp`; suíte atingiu 178 testes aprovados, mas o processo sofreu segfault no encerramento (código 139); Ruff passou (2026-10-14).
- Baseline Ruff passou. A suíte inicial informou `Ran 178 tests ... OK`, mas o intérprete saiu com código 139 após o resumo; a investigação isolou teardown dos widgets Qt de `tests/test_gui_smoke.py`, corrigido com encerramento explícito de widgets. A suíte atual passou integralmente (2026-10-14).
- Python 3.12.14 foi disponibilizado por uv. Virtualenv temporário `/tmp/ds4linux-v2-venv` instalou evdev 2.0.0, PySide6 6.12.0, pyudev 0.24.5 e Ruff 0.17.0 (2026-10-14).
- Evdev agora respeita `SYN_REPORT`, descarta eventos entre `SYN_DROPPED` e o próximo frame e reconcilia estados via `active_keys()`/`absinfo()`. Leituras EAGAIN/EINTR não são tratadas como desconexões; falha de consulta não força falsa soltura (2026-10-14).
- Leitura integral de `plan.md` e `resumo.md` confirmou que P1/P2 são tarefas executáveis aprovadas após o pedido atual, enquanto P3 está explicitamente marcado como proposta sem aprovação de produto. `INPUT-03` também exige lidar com saídas HAT e tecla (2026-10-14).
- DS4 em `/dev/input/event21` expõe D-pad como `ABS_HAT0X/Y`, sticks em `ABS_X/Y` e `ABS_RX/RY`, e demais botões/triggers. `hid_playstation`/`uhid` ativos; BlueZ pareado e conectado (2026-10-14).
- `loginctl show-user servidor` reports `Linger=yes`, sessions `2 788`. Session `2` is `Class=manager`, `Type=unspecified`, no seat, `Audit=2`; GNOME Shell PID 1906370 also has audit session `2`. The active Wayland seat session is `788`, audit `788` (2026-10-14).
- Host report: `Linger=yes`; the user manager session is audit `2`, `Class=manager`, no seat; active Wayland/seat session is audit `788`. GNOME Shell PID 1906370 has audit session `2` (2026-10-14).
