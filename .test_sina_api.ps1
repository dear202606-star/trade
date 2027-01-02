
$ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
$symbols = @("WDC", "MU", "NEM", "SPY")
foreach ($sym in $symbols) {
    $url = "https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/x/US_MinKService.getDailyK?symbol=$sym"
    try {
        $resp = Invoke-WebRequest -Uri $url -UserAgent $ua -Headers @{Referer="https://finance.sina.com.cn"} -TimeoutSec 25 -UseBasicParsing
        $text = $resp.Content
        Write-Output "=== $sym ==="
        Write-Output ("length: " + $text.Length)
        Write-Output ($text.Substring(0, [Math]::Min(300, $text.Length)))
        Write-Output ""
    } catch {
        Write-Output "=== $sym === ERROR: $_"
    }
}
