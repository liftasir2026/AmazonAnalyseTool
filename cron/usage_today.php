<?php
/**
 * Verbrauch von heute je Kampagne, ohne alte Werte.
 *
 * Amazon meldet je Kampagne „Budget-Auslastung %“ mit Zeitstempel. Wird eine Kampagne geändert (Name, Budget, Status), stempelt Amazon den
 * LETZTEN Verbrauch neu, auch wenn er von einem früheren Tag ist. Am 22.12.2026 kamen so nach dem Umbenennen rund 200 € Scheinkosten zusammen.
 * Regel: Ein Stempel direkt nach einer Änderung zählt nur, wenn die Kampagne heute schon einmal echten Verbrauch hatte.
 * state/usage_seen.json: {"day": "…", "seen": {id: 1}, "stale": {id: Zeitstempel}}; gleiche Regel in profit_check.py (usage_today).
 *
 * $rows: id => [Kosten, Zeitstempel der Auslastung, letzte Änderung der Kampagne (ISO oder Millisekunden)]
 * Rückgabe: id => Kosten (nur Werte von heute)
 */
declare(strict_types=1);

/** $report: Kosten aus Amazons Kostenbericht als Untergrenze nehmen. Für die Stundenmessung aus, sonst gäbe es Sprünge, wenn ein Bericht ankommt. */
function usage_today(string $base, array $rows, ?int $now = null, bool $report = true): array {
    $tz = new DateTimeZone('Europe/Berlin'); $n = (new DateTime('@' . ($now ?? time())))->setTimezone($tz);
    $day = $n->format('Y-m-d'); $t0 = (clone $n)->setTime(0, 0)->getTimestamp(); $out = [];
    $f = fopen($base . '/state/usage_seen.json', 'c+'); if (!$f) throw new RuntimeException('usage_seen.json nicht schreibbar');
    flock($f, LOCK_EX); $s = json_decode((string)stream_get_contents($f), true) ?: [];
    if (($s['day'] ?? '') !== $day) $s = ['day' => $day, 'seen' => [], 'stale' => []];
    $rep = is_file($base . '/state/ads_report.json') ? (json_decode((string)file_get_contents($base . '/state/ads_report.json'), true) ?: []) : [];
    $rep = ($rep['day'] ?? '') === $day ? ($rep['sp'] ?? []) + ($rep['sb'] ?? []) : [];
    foreach ($rep as $id => $c) if ($c > 0) { $s['seen'][$id] = 1; unset($s['stale'][$id]); }   // laut Bericht heute echte Kosten
    foreach ($rows as $id => [$cost, $ts, $lu]) {
        $t = $ts ? strtotime((string)$ts) : 0; if (!$t || $t < $t0) continue;   // Stand von einem früheren Tag
        $u = is_numeric($lu) ? (int)($lu / 1000) : ($lu ? strtotime((string)$lu) : 0);
        if (!isset($s['seen'][$id])) {
            if (($s['stale'][$id] ?? null) === $ts) continue;
            if ($u && $t - $u >= -30 && $t - $u <= 90) { $s['stale'][$id] = $ts; continue; }
            if ($cost > 0) $s['seen'][$id] = 1;
        }
        $out[$id] = (float)$cost;
    }
    if ($report) foreach ($rep as $id => $c) if (isset($rows[$id])) $out[$id] = max((float)$c, $out[$id] ?? 0.0);
    ftruncate($f, 0); rewind($f); fwrite($f, json_encode(['day' => $s['day'], 'seen' => (object)$s['seen'], 'stale' => (object)$s['stale']])); fflush($f); flock($f, LOCK_UN); fclose($f);
    return $out;
}
