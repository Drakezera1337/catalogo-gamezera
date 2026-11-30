@echo off
rem Para o servidor do Catalogozera (que roda sem janela)
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 8796 -State Listen -ErrorAction SilentlyContinue; if ($c) { Stop-Process -Id $c.OwningProcess -Force; Write-Host 'Catalogozera parado.' } else { Write-Host 'O Catalogozera nao estava rodando.' }"
timeout /t 3 >nul
