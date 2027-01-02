
$ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
$sym = "WDC"
$url = "https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/x/US_MinKService.getDailyK?symbol=$sym"
$resp = Invoke-WebRequest -Uri $url -UserAgent $ua -Headers @{Referer="https://finance.sina.com.cn"} -TimeoutSec 25 -UseBasicParsing
$text = $resp.Content

# 解析 JSONP
if ($text -match '(s*([.*])s*)') {
    $json = $matches[1]
    $arr = $json | ConvertFrom-Json
    Write-Output ("Total records: " + $arr.Count)
    
    # 提取日期
    $dates = @()
    foreach ($x in $arr) {
        $d = $x.d -replace "-", ""
        $c = [double]$x.c
        if ($c -gt 0 -and $d.Length -eq 8) {
            $dates += $d
        }
    }
    Write-Output ("Valid dates: " + $dates.Count)
    Write-Output ("First date: " + $dates[0])
    Write-Output ("Last date: " + $dates[-1])
    
    # 检查 202612 范围内的日期
    $dec2026 = $dates | Where-Object { $_ -ge "20261201" -and $_ -le "20261231" }
    Write-Output ("Dates in 202612: " + $dec2026.Count)
    if ($dec2026.Count -gt 0) {
        Write-Output ("First in 202612: " + $dec2026[0])
        Write-Output ("Last in 202612: " + $dec2026[-1])
    }
} else {
    Write-Output "JSONP parse failed"
}
