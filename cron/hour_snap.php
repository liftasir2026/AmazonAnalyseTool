<?php
/**
 * Stündliche Messung der Werbekosten je Artikel (nur lesen, ändert nichts bei Amazon).
 *
 * Amazon gibt Klicks/Kosten rückwirkend nur je Tag heraus. Deshalb hier einmal je Stunde (Lauf ab Minute 45) der Tagesstand:
 * Tagesbudget × Budget-Auslastung je Kampagne (SP + SB), summiert je Artikel. Kosten einer Stunde = Differenz zweier Stände.
 * Ausgewertet von hour_stats.py build → data/hour_stats.json (Tab „Nachtregel“).
 *
 * Eingebunden am Ende von nightrule.php (nutzt api() und sp_list() von dort).
 * state/hour_spend.json: {"days": {"YYYY-MM-DD": {"13": {"kamin": 12.34, …, "_": nicht zugeordnet}}}}
 */
declare(strict_types=1);

require_once __DIR__ . '/usage_today.php';

function hour_snap(string $base): array {
    $file = $base . '/state/hour_spend.json'; $day = date('Y-m-d'); $h = date('G');
    $d = is_file($file) ? (json_decode((string)file_get_contents($file), true) ?: []) : [];
    if (isset($d['days'][$day][$h])) return ['skipped' => 'schon gemessen'];
    $read = fn(string $n) => is_file("$base/data/$n") ? (json_decode((string)file_get_contents("$base/data/$n"), true) ?: []) : [];
    $asinKey = [];
    foreach ($read('unit_costs.json')['products'] ?? [] as $k => $pc) foreach ($pc['asins'] ?? [] as $v) $asinKey[$v[0]] = $k;
    if (!$asinKey) return ['error' => 'unit_costs.json ohne Artikel'];
    $st = ['stateFilter' => ['include' => ['ENABLED', 'PAUSED']]];
    $bud = $lu = $votes = $sum = $rows = $of = [];
    foreach (sp_list('/sp/campaigns/list', 'application/vnd.spCampaign.v3+json', 'campaigns', $st + ['includeExtendedDataFields' => true, 'maxResults' => 500]) as $c) { $id = (string)$c['campaignId']; $bud[$id] = (float)$c['budget']['budget']; $lu[$id] = $c['extendedData']['lastUpdateDateTime'] ?? null; }
    foreach (sp_list('/sp/productAds/list', 'application/vnd.spProductAd.v3+json', 'productAds', $st) as $a) {
        $k = $asinKey[$a['asin'] ?? ''] ?? null; $c = (string)$a['campaignId'];
        if ($k) $votes[$c][$k] = ($votes[$c][$k] ?? 0) + 1;
    }
    $add = function (?string $k, float $budget, array $x) use (&$rows, &$of, &$lu) {
        $id = (string)$x['campaignId']; $of[$id] = $k ?? '_'; $rows[$id] = [$budget * (float)$x['budgetUsagePercent'] / 100, $x['usageUpdatedTimestamp'] ?? null, $lu[$id] ?? null];
    };
    foreach (array_chunk(array_keys($bud), 100) as $ids) {
        $r = api('POST', '/sp/campaigns/budget/usage', ['campaignIds' => array_map('strval', $ids)], 'application/vnd.spcampaignbudgetusage.v1+json');
        foreach ($r['success'] ?? [] as $x) { $id = (string)$x['campaignId']; $v = $votes[$id] ?? []; arsort($v); $add($v ? (string)array_key_first($v) : null, $bud[$id], $x); }
    }
    $map = $read('sb_daily.json')['campaigns'] ?? []; $sb = []; $nt = null;
    do {
        $r = api('POST', '/sb/v4/campaigns/list', $st + ['maxResults' => 100, 'includeExtendedDataFields' => true] + ($nt ? ['nextToken' => $nt] : []), 'application/vnd.sbcampaignresource.v4+json');
        foreach ($r['campaigns'] ?? [] as $c) { $id = (string)$c['campaignId']; $sb[$id] = (float)$c['budget']; $lu[$id] = $c['extendedData']['lastUpdateDate'] ?? null; }
        $nt = $r['nextToken'] ?? null;
    } while ($nt);
    foreach (array_chunk(array_keys($sb), 100) as $ids) {
        $r = api('POST', '/sb/campaigns/budget/usage', ['campaignIds' => array_map('strval', $ids)], 'application/vnd.sbcampaignbudgetusage.v1+json');
        foreach ($r['success'] ?? [] as $x) $add($map[(string)$x['campaignId']]['key'] ?? null, $sb[(string)$x['campaignId']], $x);
    }
    foreach (usage_today($base, $rows, null, false) as $id => $v) $sum[$of[$id]] = ($sum[$of[$id]] ?? 0) + $v;   // ohne alte, neu gestempelte Werte
    $d['days'][$day][$h] = array_map(fn($v) => round($v, 2), $sum) ?: ['_' => 0];
    ksort($d['days']); $d['days'] = array_slice($d['days'], -180, null, true);
    $tmp = $file . '.tmp'; file_put_contents($tmp, json_encode($d, JSON_UNESCAPED_UNICODE)); rename($tmp, $file);
    return ['hour' => $h, 'spend' => $d['days'][$day][$h]];
}
