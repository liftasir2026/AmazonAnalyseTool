<?php
/**
 * Nachtregel – Ersatz für die Dayparting-Regeln in Scale Insights.
 *
 * Läuft per All-Inkl-Cronjob alle 15 Minuten:   …/analyse/cron/nightrule.php?token=<cron_token>
 * Lokal zum Testen:                              php cron/nightrule.php [--at=23] [--dry] [--status]
 *
 * Je Regel (cron/nightrule_config.json):
 *   mode "bid":   Beginn der Nacht → Gebote aller aktiven Keywords/Targets (+ Standardgebot der
 *                 Anzeigengruppe, + SB-Keywords) um pct % senken und den Tageswert merken.
 *                 Ende der Nacht → Tageswert zurücksetzen, aber nur, wo das Gebot noch genau
 *                 dem Nachtwert entspricht (wer nachts von Hand ändert, wird nicht überschrieben).
 *   mode "grid":  Raster Wochentag × 3-Stunden-Fenster (grid[0..6][0..7] = Gebotsänderung in %, 0 = Tagesgebot).
 *                 Gerechnet wird immer vom gemerkten Tagesgebot, nie vom schon gesenkten. Von Hand geänderte Gebote
 *                 gelten als neues Tagesgebot.
 *   mode "pause": Beginn der Nacht → aktive Anzeigengruppen pausieren, morgens genau diese wieder aktivieren.
 *
 * live=false in der Konfiguration (oder --dry): nur protokollieren, nichts bei Amazon ändern.
 * Zustand und Protokoll: state/nightrule_state.json, state/nightrule_log.json (per .htaccess gesperrt).
 */
declare(strict_types=1);
date_default_timezone_set('Europe/Berlin');
ini_set('display_errors', '0');
ini_set('serialize_precision', '-1');
set_time_limit(240);

const API_BASE = 'https://advertising-api-eu.amazon.com';
const M_KW = 'application/vnd.spKeyword.v3+json';
const M_TG = 'application/vnd.spTargetingClause.v3+json';
const M_AG = 'application/vnd.spAdGroup.v3+json';
const MAX_LATE_HOURS = 3;   // Nacht-Absenkung nur in den ersten 3 Stunden des Fensters (kein Nachholen um 4 Uhr)

$CLI = PHP_SAPI === 'cli';
$OPT = $CLI ? getopt('', ['at:', 'dow:', 'dry', 'status', 'snap']) : [];
if (!$CLI) header('Content-Type: application/json; charset=utf-8');

function done(array $d, int $code = 200): void {
    global $CLI;
    if (!$CLI) http_response_code($code);
    echo json_encode($d, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT), "\n";
    exit($code === 200 ? 0 : 1);
}

function ads_cfg(): array {
    foreach ([__DIR__ . '/../../campaign/all-inkl-cron/config.php', __DIR__ . '/../../AmazonCampaignTool/all-inkl-cron/config.php'] as $p) {
        if (is_file($p)) return require $p;
    }
    done(['ok' => false, 'error' => 'Ads-API-Konfiguration nicht gefunden'], 500);
}

$ADS = ads_cfg();
if (!$CLI) {
    $tok = (string)($_GET['token'] ?? '');
    if (empty($ADS['cron_token']) || !hash_equals((string)$ADS['cron_token'], $tok)) done(['ok' => false, 'error' => 'forbidden'], 403);
}

$STATE_DIR = __DIR__ . '/../state';
if (!is_dir($STATE_DIR)) mkdir($STATE_DIR, 0775, true);
$STATE_FILE = $STATE_DIR . '/nightrule_state.json';
$LOG_FILE = $STATE_DIR . '/nightrule_log.json';
$CFG = json_decode((string)file_get_contents(__DIR__ . '/nightrule_config.json'), true);
if (!is_array($CFG)) done(['ok' => false, 'error' => 'nightrule_config.json unlesbar'], 500);
// Im Dashboard geänderte Einstellungen (state/nightrule_settings.json, nur auf dem Server) überschreiben die Vorgaben.
$SET = is_file($STATE_DIR . '/nightrule_settings.json') ? (json_decode((string)file_get_contents($STATE_DIR . '/nightrule_settings.json'), true) ?: []) : [];
foreach ($CFG['rules'] as $k => &$r) {
    $r += ['enabled' => true, 'days' => [1, 2, 3, 4, 5, 6, 7]];
    foreach (['enabled', 'mode', 'pct', 'from_hour', 'to_hour', 'days', 'grid'] as $f) if (isset($SET['rules'][$k][$f])) $r[$f] = $SET['rules'][$k][$f];
}
unset($r);
$LIVE = !empty($SET['live'] ?? $CFG['live']) && !isset($OPT['dry']);
$MIN_BID = (float)($CFG['min_bid'] ?? 0.02);

$lock = fopen($STATE_DIR . '/nightrule.lock', 'c');
if (!flock($lock, LOCK_EX | LOCK_NB)) done(['ok' => true, 'skipped' => 'läuft bereits']);

$state = is_file($STATE_FILE) ? (json_decode((string)file_get_contents($STATE_FILE), true) ?: []) : [];
if (isset($OPT['status'])) done(['ok' => true, 'live' => $LIVE, 'state' => $state]);

// ---------- Amazon Ads API ----------
function token(): string {
    global $ADS; static $t = null; if ($t) return $t;
    $ch = curl_init('https://api.amazon.com/auth/o2/token');
    curl_setopt_array($ch, [CURLOPT_POST => true, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 30,
        CURLOPT_POSTFIELDS => http_build_query(['grant_type' => 'refresh_token', 'refresh_token' => $ADS['refresh_token'],
            'client_id' => $ADS['client_id'], 'client_secret' => $ADS['client_secret']])]);
    $d = json_decode((string)curl_exec($ch), true);
    if (empty($d['access_token'])) throw new RuntimeException('Amazon-Anmeldung fehlgeschlagen');
    return $t = $d['access_token'];
}

/** $ctype/$accept getrennt, weil SB v3 andere Medientypen für Senden und Antwort verlangt. */
function api(string $method, string $path, $body, string $ctype, ?string $accept = null): array {
    global $ADS;
    for ($try = 1; ; $try++) {
        $ch = curl_init(API_BASE . $path);
        $opt = [CURLOPT_CUSTOMREQUEST => $method, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 60,
            CURLOPT_HTTPHEADER => array_merge(['Authorization: Bearer ' . token(), 'Amazon-Advertising-API-ClientId: ' . $ADS['client_id'],
                'Amazon-Advertising-API-Scope: ' . $ADS['profile_id'], 'Accept: ' . ($accept ?? $ctype)],
                $method === 'GET' ? [] : ['Content-Type: ' . $ctype])];
        if ($body !== null) $opt[CURLOPT_POSTFIELDS] = json_encode($body);
        curl_setopt_array($ch, $opt);
        $resp = (string)curl_exec($ch); $code = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
        if (($code === 429 || $code >= 500 || $code === 0) && $try < 4) { sleep(2 * $try); continue; }
        if ($code >= 300) throw new RuntimeException("Ads-API $method $path → $code: " . substr($resp, 0, 300));
        $d = json_decode($resp, true);
        return is_array($d) ? $d : [];
    }
}

function sp_list(string $path, string $media, string $key, array $filter): array {
    $out = []; $next = null;
    do {
        $body = $filter + ['maxResults' => 1000];
        if ($next) $body['nextToken'] = $next;
        $r = api('POST', $path, $body, $media);
        foreach ($r[$key] ?? [] as $x) $out[] = $x;
        $next = $r['nextToken'] ?? null;
    } while ($next);
    return $out;
}

/** Aktive Keywords, Targets und Anzeigengruppen der angegebenen Anzeigengruppen. */
function sp_entities(array $agIds): array {
    $kw = $tg = $ag = [];
    foreach (array_chunk($agIds, 100) as $ch) {
        $f = ['adGroupIdFilter' => ['include' => $ch], 'stateFilter' => ['include' => ['ENABLED']]];
        $kw = array_merge($kw, sp_list('/sp/keywords/list', M_KW, 'keywords', $f));
        $tg = array_merge($tg, sp_list('/sp/targets/list', M_TG, 'targetingClauses', $f));
        $ag = array_merge($ag, sp_list('/sp/adGroups/list', M_AG, 'adGroups', $f));
    }
    return [$kw, $tg, $ag];
}

function sp_by_ids(string $kind, array $ids): array {
    [$path, $media, $key, $idf] = match ($kind) {
        'kw' => ['/sp/keywords/list', M_KW, 'keywords', 'keywordIdFilter'],
        'tg' => ['/sp/targets/list', M_TG, 'targetingClauses', 'targetIdFilter'],
        'ag' => ['/sp/adGroups/list', M_AG, 'adGroups', 'adGroupIdFilter'],
    };
    $idField = ['kw' => 'keywordId', 'tg' => 'targetId', 'ag' => 'adGroupId'][$kind];
    $out = [];
    foreach (array_chunk($ids, 100) as $ch) {
        foreach (sp_list($path, $media, $key, [$idf => ['include' => array_map('strval', $ch)]]) as $x) $out[(string)$x[$idField]] = $x;
    }
    return $out;
}

/** Schreibt Änderungen; liefert [erfolgreiche IDs, Fehlermeldungen]. */
function sp_put(string $kind, array $rows): array {
    [$path, $media, $key, $idField] = match ($kind) {
        'kw' => ['/sp/keywords', M_KW, 'keywords', 'keywordId'],
        'tg' => ['/sp/targets', M_TG, 'targetingClauses', 'targetId'],
        'ag' => ['/sp/adGroups', M_AG, 'adGroups', 'adGroupId'],
    };
    $ok = []; $err = [];
    foreach (array_chunk($rows, 500) as $ch) {
        $r = api('PUT', $path, [$key => $ch], $media);
        foreach ($r[$key]['success'] ?? [] as $s) $ok[] = (string)($s[$idField] ?? $ch[$s['index']][$idField] ?? '');
        foreach ($r[$key]['error'] ?? [] as $e) $err[] = ($ch[$e['index']][$idField] ?? '?') . ': ' . json_encode($e['errors'] ?? $e, JSON_UNESCAPED_UNICODE);
    }
    return [$ok, $err];
}

const SB_KW_GET = 'application/vnd.sbkeyword.v3.2+json';
const SB_KW_RESP = 'application/vnd.sbkeywordresponse.v3+json';

function sb_keywords(array $groups): array {
    $out = [];
    foreach ($groups as $g) {
        if (!is_array($g) || empty($g['campaign_id']) || empty($g['ad_group_id'])) continue;   // falsch eingetragene SB-Gruppe überspringen statt abbrechen
        $r = api('GET', '/sb/keywords?campaignIdFilter=' . $g['campaign_id'] . '&count=1000', null, SB_KW_GET);
        foreach ($r as $k) {
            if ((string)($k['adGroupId'] ?? '') === (string)$g['ad_group_id']) $out[(string)$k['keywordId']] = $k;
        }
    }
    return $out;
}

function sb_put(array $rows): array {
    $ok = []; $err = [];
    foreach (array_chunk($rows, 100) as $ch) {
        $r = api('PUT', '/sb/keywords', $ch, 'application/json', SB_KW_RESP);
        foreach ($r as $i => $x) {
            if (($x['code'] ?? '') === 'SUCCESS') $ok[] = (string)$x['keywordId'];
            else $err[] = ($ch[$i]['keywordId'] ?? '?') . ': ' . ($x['description'] ?? $x['code'] ?? json_encode($x));
        }
    }
    return [$ok, $err];
}

// ---------- Regel-Logik ----------
/** Nacht? $dow = ISO-Wochentag (1 = Mo) von heute. Eine Nacht gehört zum Wochentag, an dem sie beginnt. */
function is_night(int $h, int $dow, array $r): bool {
    if (empty($r['enabled'])) return false;
    $f = (int)$r['from_hour']; $t = (int)$r['to_hour'];
    if ($f === $t) return false;
    if ($f > $t) { if ($h >= $f) $start = $dow; elseif ($h < $t) $start = $dow === 1 ? 7 : $dow - 1; else return false; }
    else { if ($h < $f || $h >= $t) return false; $start = $dow; }
    return in_array($start, array_map('intval', $r['days'] ?? []), true);
}
function hours_into_night(int $h, array $r): int { return ($h - (int)$r['from_hour'] + 24) % 24; }
function lowered(float $bid, float $pct): float { global $MIN_BID; return max($MIN_BID, round($bid * (1 + $pct / 100), 2)); }
function same(float $a, float $b): bool { return abs($a - $b) < 0.005; }

function night_bid(array $r): array {
    global $LIVE;
    $pct = (float)$r['pct'];
    [$kw, $tg, $ag] = sp_entities($r['sp_ad_groups']);
    $items = []; $put = ['kw' => [], 'tg' => [], 'ag' => []];
    foreach ($kw as $k) if (isset($k['bid'])) { $n = lowered((float)$k['bid'], $pct); $items['kw:' . $k['keywordId']] = ['day' => (float)$k['bid'], 'night' => $n]; $put['kw'][] = ['keywordId' => (string)$k['keywordId'], 'bid' => $n]; }
    foreach ($tg as $t) if (isset($t['bid'])) { $n = lowered((float)$t['bid'], $pct); $items['tg:' . $t['targetId']] = ['day' => (float)$t['bid'], 'night' => $n]; $put['tg'][] = ['targetId' => (string)$t['targetId'], 'bid' => $n]; }
    foreach ($ag as $a) if (isset($a['defaultBid'])) { $n = lowered((float)$a['defaultBid'], $pct); $items['ag:' . $a['adGroupId']] = ['day' => (float)$a['defaultBid'], 'night' => $n]; $put['ag'][] = ['adGroupId' => (string)$a['adGroupId'], 'defaultBid' => $n]; }
    $sb = sb_keywords($r['sb_ad_groups'] ?? []);
    $sbPut = [];
    foreach ($sb as $id => $k) {
        if (strtolower((string)($k['state'] ?? '')) !== 'enabled' || !isset($k['bid'])) continue;
        $n = lowered((float)$k['bid'], $pct);
        $items['sb:' . $id] = ['day' => (float)$k['bid'], 'night' => $n, 'ag' => (string)$k['adGroupId'], 'camp' => (string)$k['campaignId']];
        $sbPut[] = ['keywordId' => (int)$id, 'adGroupId' => (int)$k['adGroupId'], 'campaignId' => (int)$k['campaignId'], 'bid' => $n];
    }
    $errors = [];
    if ($LIVE) {
        $okIds = [];
        foreach (['kw', 'tg', 'ag'] as $kind) { [$ok, $e] = sp_put($kind, $put[$kind]); foreach ($ok as $id) $okIds["$kind:$id"] = 1; $errors = array_merge($errors, $e); }
        [$ok, $e] = sb_put($sbPut); foreach ($ok as $id) $okIds["sb:$id"] = 1; $errors = array_merge($errors, $e);
        $items = array_intersect_key($items, $okIds);   // nur merken, was wirklich gesenkt wurde
    }
    return [$items, $errors];
}

function day_bid(array $items): array {
    global $LIVE;
    $ids = ['kw' => [], 'tg' => [], 'ag' => [], 'sb' => []];
    foreach ($items as $key => $v) { [$k, $id] = explode(':', $key, 2); $ids[$k][] = $id; }
    $cur = [];
    foreach (['kw', 'tg', 'ag'] as $k) if ($ids[$k]) foreach (sp_by_ids($k, $ids[$k]) as $id => $x) $cur["$k:$id"] = (float)($x['bid'] ?? $x['defaultBid'] ?? -1);
    if ($ids['sb']) {
        $groups = [];
        foreach ($items as $key => $v) if (str_starts_with($key, 'sb:')) $groups[$v['camp'] . '|' . $v['ag']] = ['campaign_id' => $v['camp'], 'ad_group_id' => $v['ag']];
        foreach (sb_keywords(array_values($groups)) as $id => $x) $cur["sb:$id"] = (float)($x['bid'] ?? -1);
    }
    $put = ['kw' => [], 'tg' => [], 'ag' => []]; $sbPut = []; $changed = 0; $missing = 0;
    foreach ($items as $key => $v) {
        if (!isset($cur[$key])) { $missing++; continue; }
        if (!same($cur[$key], (float)$v['night'])) { $changed++; continue; }   // nachts von Hand geändert → nicht anfassen
        [$k, $id] = explode(':', $key, 2);
        if ($k === 'kw') $put['kw'][] = ['keywordId' => $id, 'bid' => $v['day']];
        elseif ($k === 'tg') $put['tg'][] = ['targetId' => $id, 'bid' => $v['day']];
        elseif ($k === 'ag') $put['ag'][] = ['adGroupId' => $id, 'defaultBid' => $v['day']];
        else $sbPut[] = ['keywordId' => (int)$id, 'adGroupId' => (int)$v['ag'], 'campaignId' => (int)$v['camp'], 'bid' => $v['day']];
    }
    $n = count($put['kw']) + count($put['tg']) + count($put['ag']) + count($sbPut);
    $errors = [];
    if ($LIVE) {
        foreach (['kw', 'tg', 'ag'] as $kind) { [, $e] = sp_put($kind, $put[$kind]); $errors = array_merge($errors, $e); }
        [, $e] = sb_put($sbPut); $errors = array_merge($errors, $e);
    }
    return ['restored' => $n, 'skipped_manual' => $changed, 'missing' => $missing, 'errors' => $errors];
}

function night_pause(array $r): array {
    global $LIVE;
    [, , $ag] = sp_entities($r['sp_ad_groups']);
    $items = []; $rows = [];
    foreach ($ag as $a) { $items['ag:' . $a['adGroupId']] = ['day' => 'ENABLED', 'night' => 'PAUSED']; $rows[] = ['adGroupId' => (string)$a['adGroupId'], 'state' => 'PAUSED']; }
    $errors = [];
    if ($LIVE) { [$ok, $errors] = sp_put('ag', $rows); $items = array_intersect_key($items, array_flip(array_map(fn($i) => "ag:$i", $ok))); }
    return [$items, $errors];
}

function day_pause(array $items): array {
    global $LIVE;
    $ids = array_map(fn($k) => substr($k, 3), array_keys($items));
    $cur = $ids ? sp_by_ids('ag', $ids) : [];
    $rows = []; $changed = 0; $missing = 0;
    foreach ($ids as $id) {
        if (!isset($cur[$id])) { $missing++; continue; }
        if (strtoupper((string)$cur[$id]['state']) !== 'PAUSED') { $changed++; continue; }
        $rows[] = ['adGroupId' => $id, 'state' => 'ENABLED'];
    }
    $errors = [];
    if ($LIVE) [, $errors] = sp_put('ag', $rows);
    return ['restored' => count($rows), 'skipped_manual' => $changed, 'missing' => $missing, 'errors' => $errors];
}

// ---------- Raster ----------
function save_state(): void {
    global $state, $STATE_FILE;
    $tmp = $STATE_FILE . '.tmp'; file_put_contents($tmp, json_encode($state, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT)); rename($tmp, $STATE_FILE);
}
function grid_pct(array $r, int $dow, int $h): int { return empty($r['enabled']) ? 0 : max(-90, min(30, (int)($r['grid'][$dow - 1][intdiv($h, 3)] ?? 0))); }
/** Steht das Gebot noch auf dem Wert, den die Regel gesetzt hat (oder kurz davor, falls ein Lauf abgebrochen ist)? */
function is_ours(?array $it, float $cur): bool { return $it && (same($cur, (float)$it['night']) || (isset($it['prev']) && same($cur, (float)$it['prev']))); }

/**
 * Setzt alle Gebote der Regel auf Tagesgebot × (1 + $q %). $q = 0: zurück auf das Tagesgebot.
 * Vor dem Schreiben wird der Plan gespeichert (day, night = neu, prev = alt) – bricht der Lauf ab, kennt der nächste das Tagesgebot trotzdem.
 * Ergebnis: [verbleibende Einträge, Zahl geänderter Gebote, Fehler]
 */
function grid_apply(string $key, array $r, array $items, int $q): array {
    global $LIVE, $state;
    [$kw, $tg, $ag] = sp_entities($r['sp_ad_groups']);
    $cur = [];
    foreach ($kw as $x) if (isset($x['bid'])) $cur['kw:' . $x['keywordId']] = ['bid' => (float)$x['bid']];
    foreach ($tg as $x) if (isset($x['bid'])) $cur['tg:' . $x['targetId']] = ['bid' => (float)$x['bid']];
    foreach ($ag as $x) if (isset($x['defaultBid'])) $cur['ag:' . $x['adGroupId']] = ['bid' => (float)$x['defaultBid']];
    $sbCur = fn(array $k) => ['bid' => (float)$k['bid'], 'ag' => (string)$k['adGroupId'], 'camp' => (string)$k['campaignId']];
    foreach (sb_keywords($r['sb_ad_groups'] ?? []) as $id => $k) if (strtolower((string)($k['state'] ?? '')) === 'enabled' && isset($k['bid'])) $cur["sb:$id"] = $sbCur($k);
    $new = [];
    $rest = array_diff_key($items, $cur);   // inzwischen pausiert oder aus der Regel genommen
    if ($q !== 0) $new = $rest;
    elseif ($rest) {
        $ids = ['kw' => [], 'tg' => [], 'ag' => []]; $groups = [];
        foreach ($rest as $k => $v) { [$t, $id] = explode(':', $k, 2); if ($t === 'sb') $groups[$v['camp'] . '|' . $v['ag']] = ['campaign_id' => $v['camp'], 'ad_group_id' => $v['ag']]; else $ids[$t][] = $id; }
        foreach ($ids as $t => $l) if ($l) foreach (sp_by_ids($t, $l) as $id => $x) if (strtoupper((string)($x['state'] ?? '')) !== 'ARCHIVED' && isset($rest["$t:$id"])) $cur["$t:$id"] = ['bid' => (float)($x['bid'] ?? $x['defaultBid'] ?? 0)];
        if ($groups) foreach (sb_keywords(array_values($groups)) as $id => $k) if (isset($rest["sb:$id"]) && strtolower((string)($k['state'] ?? '')) !== 'archived') $cur["sb:$id"] = $sbCur($k);
    }
    $put = ['kw' => [], 'tg' => [], 'ag' => []]; $sbPut = [];
    foreach ($cur as $k => $c) {
        $base = is_ours($items[$k] ?? null, $c['bid']) ? (float)$items[$k]['day'] : $c['bid'];
        $to = $q === 0 ? $base : lowered($base, $q);
        $it = ['day' => $base, 'night' => $to] + (isset($c['ag']) ? ['ag' => $c['ag'], 'camp' => $c['camp']] : []);
        if (same($to, $c['bid'])) { if ($q !== 0) $new[$k] = $it; continue; }
        $new[$k] = $it + ['prev' => $c['bid']];
        [$t, $id] = explode(':', $k, 2);
        if ($t === 'kw') $put['kw'][] = ['keywordId' => $id, 'bid' => $to];
        elseif ($t === 'tg') $put['tg'][] = ['targetId' => $id, 'bid' => $to];
        elseif ($t === 'ag') $put['ag'][] = ['adGroupId' => $id, 'defaultBid' => $to];
        else $sbPut[] = ['keywordId' => (int)$id, 'adGroupId' => (int)$c['ag'], 'campaignId' => (int)$c['camp'], 'bid' => $to];
    }
    $n = count($put['kw']) + count($put['tg']) + count($put['ag']) + count($sbPut);
    if (!$LIVE) return [[], $n, []];
    $state[$key]['items'] = $new; $state[$key]['phase'] = 'night'; $state[$key]['mode'] = 'grid'; $state[$key]['live'] = true; save_state();
    $errors = []; $done = [];
    foreach ($put as $t => $rows) { [$ok, $e] = sp_put($t, $rows); foreach ($ok as $id) $done[] = "$t:$id"; $errors = array_merge($errors, $e); }
    [$ok, $e] = sb_put($sbPut); foreach ($ok as $id) $done[] = "sb:$id"; $errors = array_merge($errors, $e);
    foreach ($done as $k) { if ($q === 0) unset($new[$k]); else unset($new[$k]['prev']); }
    return [$new, count($done), $errors];
}

// ---------- Ablauf ----------
$hour = isset($OPT['at']) ? (int)$OPT['at'] : (int)date('G');
$dow = isset($OPT['dow']) ? (int)$OPT['dow'] : (int)date('N');
$now = date('c');
$report = ['ok' => true, 'time' => $now, 'hour' => $hour, 'live' => $LIVE, 'rules' => []];
$logAdd = [];

foreach ($CFG['rules'] as $key => $r) {
    $st = $state[$key] ?? ['phase' => 'day'];
    $night = is_night($hour, $dow, $r);
    try {
        if ($st['phase'] === 'night' && ($st['mode'] ?? '') === 'pause' && $r['mode'] !== 'pause') {   // Art gewechselt: pausierte Gruppen erst wieder einschalten
            $liveNow = $LIVE; $LIVE = !empty($st['live']) && !isset($OPT['dry']); $res = day_pause($st['items'] ?? []); $LIVE = $liveNow;
            $logAdd[] = ['ts' => $now, 'rule' => $key, 'action' => 'tag: zurückgesetzt', 'live' => !empty($st['live'])] + $res;
            $st = $state[$key] = ['phase' => 'day', 'since' => $now];
        }
        if ($r['mode'] === 'grid') {
            $ours = $st['phase'] === 'night' && !empty($st['live']);
            $old = $st['phase'] === 'night' ? (int)($st['pct'] ?? 0) : 0; $items = $ours ? ($st['items'] ?? []) : [];
            $q = grid_pct($r, $dow, $hour);
            if ($ours && !$LIVE) {   // auf Probe gestellt, während gesenkt ist: erst echt zurücksetzen
                if (isset($OPT['dry'])) { $report['rules'][$key] = "Raster: jetzt $old %, laut Raster $q % (nur Anzeige)"; continue; }
                $q = 0; $LIVE = true; $back = true;
            } else $back = false;
            if ($q === $old && ($q !== 0 || !$items) && (!$ours || ($st['mode'] ?? '') === 'grid') && ($LIVE === !empty($st['live']) || $q === 0)) { $report['rules'][$key] = "Raster $q % (nichts zu tun)"; continue; }
            try { [$left, $n, $errors] = grid_apply($key, $r, $items, $q); } finally { if ($back) $LIVE = false; }
            $isLive = $LIVE || $back;
            $state[$key] = $q !== 0 || $left ? ['phase' => 'night', 'since' => $now, 'live' => $isLive, 'mode' => 'grid', 'pct' => $q, 'items' => $left] : ['phase' => 'day', 'since' => $now, 'live' => $isLive, 'mode' => 'grid'];
            $entry = ['ts' => $now, 'rule' => $key, 'action' => $q === 0 ? 'Raster: Tagesgebot' : 'Raster: ' . ($q > 0 ? '+' : '−') . abs($q) . ' %', 'live' => $isLive, 'count' => $n, 'errors' => array_slice($errors, 0, 10)];
            if ($n || $errors || $q !== $old) $logAdd[] = $entry;
            $report['rules'][$key] = $entry; save_state();
            continue;
        }
        if ($night && $st['phase'] !== 'night') {
            if (hours_into_night($hour, $r) >= MAX_LATE_HOURS) { $report['rules'][$key] = 'Nacht verpasst (zu spät), bleibt Tag'; continue; }
            [$items, $errors] = $r['mode'] === 'pause' ? night_pause($r) : night_bid($r);
            $state[$key] = ['phase' => 'night', 'since' => $now, 'live' => $LIVE, 'mode' => $r['mode'], 'pct' => $r['pct'] ?? null, 'items' => $items];
            $entry = ['ts' => $now, 'rule' => $key, 'action' => $r['mode'] === 'pause' ? 'nacht: pausiert' : 'nacht: gesenkt', 'live' => $LIVE, 'count' => count($items), 'errors' => array_slice($errors, 0, 10)];
            if (!$LIVE) $entry['sample'] = array_slice($items, 0, 5, true);
            $logAdd[] = $entry; $report['rules'][$key] = $entry;
        } elseif (!$night && $st['phase'] === 'night') {
            // Zurücksetzen so, wie die Nacht lief: war sie scharf, wird auch scharf zurückgesetzt (auch wenn inzwischen auf Probe gestellt)
            $liveNow = $LIVE; $LIVE = !empty($st['live']) && !isset($OPT['dry']);
            $res = ($st['mode'] ?? $r['mode']) === 'pause' ? day_pause($st['items'] ?? []) : day_bid($st['items'] ?? []);
            $state[$key] = ['phase' => 'day', 'since' => $now, 'live' => $LIVE];
            $entry = ['ts' => $now, 'rule' => $key, 'action' => 'tag: zurückgesetzt', 'live' => $LIVE] + $res;
            $LIVE = $liveNow;
            $entry['errors'] = array_slice($entry['errors'], 0, 10);
            $logAdd[] = $entry; $report['rules'][$key] = $entry;
        } else {
            $report['rules'][$key] = $st['phase'] . ' (nichts zu tun)';
        }
    } catch (Throwable $e) {
        $entry = ['ts' => $now, 'rule' => $key, 'action' => 'fehler', 'live' => $LIVE, 'error' => $e->getMessage()];
        $logAdd[] = $entry; $report['rules'][$key] = $entry; $report['ok'] = false;
    }
}

// „Alle Kampagnen pausieren“ aus dem Dashboard (api.php pause_all): zur vermerkten Zeit (06:00) wieder einschalten
$PA_FILE = $STATE_DIR . '/pause_all.json';
if (is_file($PA_FILE) && !isset($OPT['dry'])) {
    $pa = json_decode((string)file_get_contents($PA_FILE), true) ?: []; $nowKey = isset($OPT['at']) ? date('Y-m-d') . sprintf(' %02d:00', $hour) : date('Y-m-d H:i');
    foreach ($pa as $pk => $e) {
        if (($e['resume_at'] ?? '9999') > $nowKey) continue;
        $okIds = []; $errs = [];
        try {
            $sp = array_values(array_filter($e['campaigns'] ?? [], fn($c) => $c['type'] === 'sp'));
            $sb = array_values(array_filter($e['campaigns'] ?? [], fn($c) => $c['type'] === 'sb'));
            foreach (array_chunk($sp, 100) as $ch) {
                $r = api('PUT', '/sp/campaigns', ['campaigns' => array_map(fn($c) => ['campaignId' => $c['id'], 'state' => 'ENABLED'], $ch)], 'application/vnd.spCampaign.v3+json');
                foreach ($r['campaigns']['success'] ?? [] as $x) $okIds[] = (string)($x['campaignId'] ?? '');
                foreach ($r['campaigns']['error'] ?? [] as $x) $errs[] = ($ch[$x['index']]['name'] ?? '?') . ': ' . json_encode($x['errors'] ?? $x, JSON_UNESCAPED_UNICODE);
            }
            foreach (array_chunk($sb, 10) as $ch) {
                $r = api('PUT', '/sb/v4/campaigns', ['campaigns' => array_map(fn($c) => ['campaignId' => $c['id'], 'state' => 'ENABLED'], $ch)], 'application/vnd.sbcampaignresource.v4+json');
                foreach ($r['campaigns']['success'] ?? [] as $x) $okIds[] = (string)($x['campaignId'] ?? '');
                foreach ($r['campaigns']['error'] ?? [] as $x) $errs[] = ($ch[$x['index']]['name'] ?? '?') . ': ' . json_encode($x['errors'] ?? $x, JSON_UNESCAPED_UNICODE);
            }
            $sd = array_values(array_filter($e['campaigns'] ?? [], fn($c) => $c['type'] === 'sd'));   // Sponsored Display (Komplett-Pause)
            foreach ($sd ? api('PUT', '/sd/campaigns', array_map(fn($c) => ['campaignId' => (int)$c['id'], 'state' => 'enabled'], $sd), 'application/json') : [] as $x) {
                if (($x['code'] ?? '') === 'SUCCESS') $okIds[] = (string)$x['campaignId']; else $errs[] = 'SD: ' . json_encode($x, JSON_UNESCAPED_UNICODE);
            }
        } catch (Throwable $ex) { $errs[] = $ex->getMessage(); }
        $left = array_values(array_filter($e['campaigns'] ?? [], fn($c) => !in_array($c['id'], $okIds, true)));
        if ($left) { $pa[$pk]['campaigns'] = $left; $pa[$pk]['resume_errors'] = array_slice($errs, 0, 5); } else unset($pa[$pk]);
        $entry = ['ts' => $now, 'rule' => $pk, 'action' => 'alle Kampagnen wieder an (Pause aus dem Dashboard)', 'live' => true, 'restored' => count($okIds), 'errors' => array_slice($errs, 0, 10)];
        $logAdd[] = $entry; $report['pause_all'][$pk] = $entry;
    }
    file_put_contents($PA_FILE, json_encode($pa, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT));
}
save_state();
if ($logAdd) {
    $log = is_file($LOG_FILE) ? (json_decode((string)file_get_contents($LOG_FILE), true) ?: []) : [];
    $log = array_slice(array_merge($log, $logAdd), -400);
    file_put_contents($LOG_FILE, json_encode($log, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT));
}
// Einmal je Stunde Werbekosten je Artikel messen (nur lesen) – nach allem anderen, ein Fehler hier stört die Nachtregel nicht
if ($CLI ? isset($OPT['snap']) : (int)date('i') >= 45) {
    try { require_once __DIR__ . '/hour_snap.php'; $report['messung'] = hour_snap(dirname(__DIR__)); }
    catch (Throwable $e) { $report['messung'] = ['error' => $e->getMessage()]; }
}
// Amazons Kostenbericht von heute abholen bzw. anfordern (nur lesen)
if (!$CLI || isset($OPT['snap'])) {
    try { require_once __DIR__ . '/ads_report.php'; $report['kostenbericht'] = ads_report_tick(dirname(__DIR__)); }
    catch (Throwable $e) { $report['kostenbericht'] = ['error' => $e->getMessage()]; }
}
done($report);
