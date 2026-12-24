@echo off
setlocal
set "vswhere=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
set "vsRoot="
for /f "usebackq delims=" %%i in (`"%vswhere%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "vsRoot=%%i"
if not defined vsRoot echo Visual Studio C++ build tools not found& exit /b 1
call "%vsRoot%\VC\Auxiliary\Build\vcvars32.bat" >nul
if errorlevel 1 exit /b 1
cd /d "%~dp0.."
if not exist build\native mkdir build\native
cl /nologo /utf-8 /std:c++17 /EHsc /W4 /O2 /MT native\engine_test.cpp /Fo:build\native\engine_test.obj /Fe:build\native\engine_test.exe /link user32.lib
if errorlevel 1 exit /b 1
build\native\engine_test.exe
exit /b %errorlevel%
