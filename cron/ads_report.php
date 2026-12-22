<?php
/**
 * Amazons Kostenbericht von heute (Kosten je Kampagne, SP + SB) im Hintergrund holen – nur lesen, ändert nichts bei Amazon.
 *
 * Läuft am Ende jedes nightrule.php-Aufrufs (alle 15 Min.): offenen Bericht abholen, sonst ab 7 Uhr höchstens einmal je Stunde einen neuen anfordern.
 * Amazon braucht dafür meist 20–40 Min. usage_today.php nimmt den Bericht als Untergrenze je Kampagne: die schnelle Budget-Auslastung lag
 * am 22.12.2026 bei einigen Kampagnen 20–50 % unter dem Bericht (Grund unbekannt, keine Budgetregeln).
 *
 * state/ads_report.json: {"day", "sp": {id: Kosten}, "sb": {…}, "at": "JJJJMMTT HH:MM" (abgeholt), "from": {"sp": "HH:MM"} (angefordert),
 *                         "asked": {"sp": Unixzeit}, "pend": {"sp": {"id", "ts"}}}
 */
declare(strict_types=1);
const ADS_REP_MEDIA = 'application/vnd.createasyncreportrequest.v3+json';

function ads_report_tick(string $base): array {
    $file = $base . '/state/ads_report.json'; $day = date('Y-m-d'); $now = time(); $log = [];
    $s = is_file($file) ? (json_decode((string)file_get_contents($file), true) ?: []) : [];
    if (($s['day'] ?? '') !== $day) $s = ['day' => $day];
    foreach (['sp' => ['SPONSORED_PRODUCTS', 'spCampaigns'], 'sb' => ['SPONSORED_BRANDS', 'sbCampaigns']] as $k => [$prod, $type]) {
        try {
            if ($p = $s['pend'][$k] ?? null) {
                $r = api('GET', '/reporting/reports/' . rawurlencode($p['id']), null, 'application/json', ADS_REP_MEDIA);
                $st = $r['status'] ?? '?'; $log[$k] = $st;
                if ($st === 'COMPLETED') {
                    $ch = curl_init((string)$r['url']); curl_setopt_array($ch, [CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 60]); $gz = (string)curl_exec($ch);
                    $rows = json_decode((string)@gzdecode($gz), true);
                    if (!is_array($rows)) throw new RuntimeException('Bericht nicht lesbar');
                    $c = []; foreach ($rows as $x) if (($x['cost'] ?? 0) > 0) $c[(string)$x['campaignId']] = round(($c[(string)$x['campaignId']] ?? 0) + (float)$x['cost'], 2);
                    $s[$k] = $c; $s['at'] = date('Ymd H:i'); $s['from'][$k] = date('H:i', $p['ts']); $log[$k] = 'fertig: ' . round(array_sum($c), 2) . ' €';
                }
                if ($st === 'COMPLETED' || $st === 'FAILED' || $now - $p['ts'] > 10800) unset($s['pend'][$k]);
            }
            if (empty($s['pend'][$k]) && (int)date('G') >= 7 && $now - ($s['asked'][$k] ?? 0) >= 3300) {
                $s['asked'][$k] = $now;   // auch bei Fehlern erst in einer Stunde wieder
                try {
                    $id = api('POST', '/reporting/reports', ['name' => "kosten-heute-$k-$day-$now", 'startDate' => $day, 'endDate' => $day,
                        'configuration' => ['adProduct' => $prod, 'groupBy' => ['campaign'], 'reportTypeId' => $type, 'timeUnit' => 'SUMMARY', 'format' => 'GZIP_JSON',
                            'columns' => ['campaignId', 'cost', 'clicks']]], ADS_REP_MEDIA)['reportId'] ?? '';
                } catch (Throwable $e) {   // 425: gleicher Bericht läuft schon, Amazon nennt dessen ID
                    if (!str_contains($e->getMessage(), '425') || !preg_match('/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/', substr($e->getMessage(), strpos($e->getMessage(), '425')), $m)) throw $e;
                    $id = $m[0];
                }
                if ($id) { $s['pend'][$k] = ['id' => $id, 'ts' => $now]; $log[$k] = ($log[$k] ?? '') . ' angefordert'; }
            }
        } catch (Throwable $e) { $log[$k] = 'Fehler: ' . substr($e->getMessage(), 0, 200); }
    }
    file_put_contents($file . '.tmp', json_encode($s)); rename($file . '.tmp', $file);
    return $log;
}
