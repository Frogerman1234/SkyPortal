@echo off
rem Needs a 64-bit MinGW-w64 gcc on PATH.
cd /d "%~dp0"
gcc -m64 -O2 -Wall -shared -static -o winusb.dll winusb_proxy.c winusb.def
