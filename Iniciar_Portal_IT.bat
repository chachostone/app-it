@echo off
title Portal Integral IT - Servidor Local
cd /d "%~dp0"
echo Iniciando Portal Integral IT...
call venv\Scripts\activate.bat
streamlit run portal_it.py
pause
