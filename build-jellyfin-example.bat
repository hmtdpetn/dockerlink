@echo off
cd /d "%~dp0"
python build.py --package DockerLinkJellyfin --display-name Jellyfin --default-port 8096
pause
