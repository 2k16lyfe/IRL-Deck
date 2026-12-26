# Run as Administrator
Remove-NetFirewallRule -DisplayName "IRLDeck*" -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName "IRLDeck SRT" -Direction Inbound -Protocol UDP -LocalPort 8890 -Action Allow -Profile Any
New-NetFirewallRule -DisplayName "IRLDeck TCP" -Direction Inbound -Protocol TCP -LocalPort 1935,8787 -Action Allow -Profile Any -RemoteAddress LocalSubnet,100.64.0.0/10
