@echo off
rem Run from an "x64 Native Tools Command Prompt for VS".
cd /d "%~dp0"
cl /nologo /O2 /W3 /MT /LD winusb_proxy.c /Fe:winusb.dll /link /DEF:winusb.def /MACHINE:X64
