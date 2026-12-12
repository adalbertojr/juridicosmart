@echo off
rem JuridicoSmart - vigia: atende o botao Capturar (fica ligado, minimizado)
cd /d "%~dp0"
start "JuridicoSmart vigia" /min py capturar_fichas.py --vigiar
