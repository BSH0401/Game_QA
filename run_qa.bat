@echo off
chcp 65001 > nul
cd /d "%~dp0"
python qa.py run --publish %*
python qa.py serve
