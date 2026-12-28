<?php
/**
 * Aktionen der Artikel-Analyse ausführen (Amazon Ads API, Sponsored Products v3).
 *
 * GET  api.php?action=state                       → Status aller Aktionen (Protokoll)
 * GET  api.php?action=changes                     → alle Änderungen über alle Tage (je Keyword/Target/Kampagne)
 * POST api.php  {action:"check",   id}            → aktuellen Wert bei Amazon lesen (ändert nichts)
 * POST api.php  {action:"execute", id, value}     → ausführen (mit Drift-Prüfung und Grenzen)
 * POST api.php  {action:"reject",  id}            → ablehnen
 * POST api.php  {action:"undo",    id}            → ausgeführte Aktion zurücknehmen
 *
 * Aktionen stehen in data/<datum>.json unter products[].actions[] (vom täglichen Lauf erzeugt).
 * Der Status wird in state/actions_log.json gespeichert (wird vom Deploy nie überschrieben).
 * Zugriff: liegt unter /tools/ und damit hinter dem Tools-Login.
 */
declare(strict_types=1);
header('Content-Type: application/json; charset=utf-8');
date_default_timezone_set('Europe/Berlin');
ini_set('serialize_precision', '-1');
ini_set('display_errors', '0');

const API_BASE = 'https://advertising-api-eu.amazon.com';
const ALLOWED_TYPES = ['sb_keyword_bid', 'keyword_bid', 'target_bid', 'keyword_state', 'target_state', 'campaign_state', 'ad_group_state', 'nightrule_group', 'placement_tos', 'create_exact', 'campaign_name'];
const BID_MIN = 0.10;
const BID_MAX = 3.00;
const MAX_BID_CHANGE = 0.30;   // ±30 % pro Aktion
const TOS_MAX = 200;           // Top-of-Search-Aufschlag in %
const HOUR_FROM = 6;           // Ausführung nur 06:00–21:59 (Nachtregel)
const HOUR_TO = 22;
/** Beginn der Nacht = frühester Start einer aktiven Nachtregel (Dashboard-Einstellung vor Vorgabe), höchstens 22 Uhr. */
function night_start(): int {
    $cfg = json_decode((string)@file_get_contents(__DIR__ . '/cron/nightrule_config.json'), true) ?: [];
    $set = json_decode((string)@file_get_contents(__DIR__ . '/state/nightrule_settings.json'), true) ?: [];
    $h = HOUR_TO;
    foreach (($cfg['rules'] ?? []) as $k => $r) {
        $m = array_merge($r, $set['rules'][$k] ?? []);
        if (($m['enabled'] ?? true) && ($m['mode'] ?? '') !== 'grid' && isset($m['from_hour']) && (int)$m['from_hour'] >= 12) $h = min($h, (int)$m['from_hour']);
    }
    return $h;
}

function out(array $data, int $code = 200): void { http_response_code($code); echo json_encode($data, JSON_UNESCAPED_UNICODE); exit; }
function fail(string $msg, int $code = 400): void { out(['ok' => false, 'error' => $msg], $code); }

function cfg(): array {
    foreach ([__DIR__ . '/../campaign/all-inkl-cron/config.php', __DIR__ . '/../AmazonCampaignTool/all-inkl-cron/config.php'] as $p) {
        if (is_file($p)) return require $p;
    }
    fail('Ads-API-Konfiguration nicht gefunden', 500);
}

// ---------- Status-Protokoll ----------
function log_path(): string { $d = __DIR__ . '/state'; if (!is_dir($d)) mkdir($d, 0775, true); return $d . '/actions_log.json'; }
function log_read(): array { $p = log_path(); return is_file($p) ? (json_decode((string)file_get_contents($p), true) ?: []) : []; }
function log_write(string $id, array $entry): array {
    $fp = fopen(log_path(), 'c+'); flock($fp, LOCK_EX);
    $raw = stream_get_contents($fp); $all = $raw ? (json_decode($raw, true) ?: []) : [];
    $all[$id] = array_merge($all[$id] ?? [], $entry, ['updated_at' => date('d.m.Y H:i')]);
    $all[$id]['history'][] = ['at' => date('d.m.Y H:i'), 'status' => $entry['status'] ?? null, 'value' => $entry['value'] ?? null, 'previous' => $entry['previous'] ?? null, 'msg' => $entry['message'] ?? null];
    ftruncate($fp, 0); rewind($fp); fwrite($fp, json_encode($all, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT)); fflush($fp); flock($fp, LOCK_UN); fclose($fp);
    return $all[$id];
}

// ---------- Warum pausiert? (dauerhaft je Keyword k<ID>, Target t<ID>, Kampagne c<ID> – überlebt den Tageswechsel) ----------
const PAUSE_REASONS = ['performance', 'ranking', 'other'];
function pr_path(): string { return dirname(log_path()) . '/pause_reasons.json'; }
function pr_read(): array { $p = pr_path(); return is_file($p) ? (json_decode((string)file_get_contents($p), true) ?: []) : []; }
/** Grund aus der Anfrage; null = keiner mitgeschickt */
function pr_input(array $in): ?array {
    if (!isset($in['reasons'])) return null;
    $r = array_values(array_intersect(PAUSE_REASONS, array_map('strval', (array)$in['reasons'])));
    if (!$r) fail('Bitte mindestens einen Grund auswählen');
    return ['reasons' => $r, 'note' => mb_substr(trim((string)($in['note'] ?? '')), 0, 300)];
}
/** Einträge setzen (Array) oder entfernen (null) */
function pr_set(array $entries): void {
    $fp = fopen(pr_path(), 'c+'); flock($fp, LOCK_EX);
    $all = json_decode((string)stream_get_contents($fp), true) ?: [];
    foreach ($entries as $k => $e) { if ($e === null) unset($all[$k]); else $all[$k] = $e + ['at' => $all[$k]['at'] ?? date('Y-m-d H:i')]; }
    ftruncate($fp, 0); rewind($fp); fwrite($fp, json_encode((object)$all, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT)); fflush($fp); flock($fp, LOCK_UN); fclose($fp);
}

// ---------- Aktion aus der Tagesdatei laden ----------
function find_action(string $id): array {
    if (!preg_match('/^(\d{4}-\d{2}-\d{2})-[a-z0-9-]+$/', $id, $m)) fail('Ungültige Aktions-ID');
    $file = __DIR__ . '/data/' . $m[1] . '.json';
    if (!is_file($file)) fail('Tagesdatei nicht gefunden');
    $data = json_decode((string)file_get_contents($file), true);
    foreach ($data['products'] ?? [] as $p) foreach ($p['actions'] ?? [] as $a) if (($a['id'] ?? '') === $id) return $a;
    fail('Aktion nicht gefunden', 404);
}

// ---------- Änderungsprotokoll je Keyword/Target/Kampagne (über alle Tage) ----------
function source_of(array $a): string {
    $r = $a['reason'] ?? '';
    if (str_contains($r, 'Ranking-Tabelle')) return 'Ranking-Tabelle';
    if (str_contains($r, 'Keywords & Targets')) return 'Keywords & Targets';
    if (str_contains($r, 'Auto-Kampagnen')) return 'Auto-Kampagnen';
    if (str_contains($r, 'Produkt-Target')) return 'Produkt-Targets';
    if (($a['type'] ?? '') === 'campaign_state') return 'Kampagne an/aus';
    if (($a['type'] ?? '') === 'ad_group_state') return 'Anzeigengruppe an/aus';
    if (($a['type'] ?? '') === 'campaign_name') return 'Kampagnenname';
    if (($a['type'] ?? '') === 'nightrule_group') return 'Nachtregel';
    return 'Aktionen zum Bestätigen';
}
function changes(): array {
    $days = []; $out = [];
    foreach (log_read() as $id => $l) {
        if (!preg_match('/^(\d{4}-\d{2}-\d{2})-([a-z0-9]+)-/', (string)$id, $m)) continue;
        if (!array_key_exists($m[1], $days)) {
            $f = __DIR__ . '/data/' . $m[1] . '.json'; $idx = [];
            if (is_file($f)) foreach ((json_decode((string)file_get_contents($f), true)['products'] ?? []) as $p)
                foreach ($p['actions'] ?? [] as $a) $idx[$a['id'] ?? ''] = $a + ['_product' => $p['key'] ?? ''];
            $days[$m[1]] = $idx;
        }
        $a = $days[$m[1]][$id] ?? null;
        if (!$a && preg_match('/^(.+)-st(?:-([kt])(\d+))?$/', (string)$id, $ms) && ($b = $days[$m[1]][$ms[1]] ?? null))
            $a = ['type' => 'campaign_state', 'label' => empty($ms[2]) ? 'Kampagnenstatus' : (($b['type'] ?? '') === 'sb_keyword_bid' ? $b['label'] . ' an/aus' : (($ms[2] === 'k' ? 'Keyword ' : 'Target ') . $ms[3] . ' an/aus'))] + $b;
        if (!$a) continue;
        foreach ($l['history'] ?? [] as $h) {
            if (!in_array($h['status'] ?? '', ['executed', 'undone', 'drift'], true)) continue;
            $prev = $h['previous'] ?? null; $val = $h['value'] ?? null;
            if (preg_match('/:\s*(.+?)\s*→\s*(.+)$/u', (string)($h['msg'] ?? ''), $mm)) { $prev ??= $mm[1]; $val = $mm[2]; }
            $t = DateTime::createFromFormat('d.m.Y H:i', (string)$h['at']);
            $out[] = ['at' => $h['at'], 'ts' => $t ? $t->format('Y-m-d H:i') : '', 'status' => $h['status'], 'previous' => $prev, 'value' => $val,
                      'msg' => $h['msg'] ?? '', 'id' => $id, 'product' => $a['_product'], 'type' => $a['type'] ?? '', 'entity_id' => (string)($a['entity_id'] ?? ''),
                      'campaign_id' => (string)($a['campaign_id'] ?? ''), 'label' => $a['label'] ?? '', 'campaign' => $a['campaign_name'] ?? '', 'source' => source_of($a)];
        }
    }
    usort($out, fn($x, $y) => strcmp($y['ts'], $x['ts']));
    return $out;
}

// ---------- Amazon Ads API ----------
function token(array $c): string {
    static $t = null; if ($t) return $t;
    $ch = curl_init('https://api.amazon.com/auth/o2/token');
    curl_setopt_array($ch, [CURLOPT_POST => true, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 30,
        CURLOPT_POSTFIELDS => http_build_query(['grant_type' => 'refresh_token', 'refresh_token' => $c['refresh_token'], 'client_id' => $c['client_id'], 'client_secret' => $c['client_secret']])]);
    $body = (string)curl_exec($ch); $code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    $d = json_decode($body, true);
    if ($code !== 200 || empty($d['access_token'])) fail('Amazon-Anmeldung fehlgeschlagen', 502);
    return $t = $d['access_token'];
}
function ads(string $method, string $path, string $media, array $body): array {
    $c = cfg();
    $ch = curl_init(API_BASE . $path);
    curl_setopt_array($ch, [CURLOPT_CUSTOMREQUEST => $method, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 30,
        CURLOPT_POSTFIELDS => json_encode($body),
        CURLOPT_HTTPHEADER => ['Authorization: Bearer ' . token($c), 'Amazon-Advertising-API-ClientId: ' . $c['client_id'],
            'Amazon-Advertising-API-Scope: ' . $c['profile_id'], 'Content-Type: ' . $media, 'Accept: ' . $media]]);
    $resp = (string)curl_exec($ch); $code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    $d = json_decode($resp, true);
    if ($code >= 300) fail('Amazon-API-Fehler ' . $code . ': ' . substr($resp, 0, 300), 502);
    return is_array($d) ? $d : [];
}

const MEDIA = ['ad_group' => 'application/vnd.spAdGroup.v3+json', 'keyword' => 'application/vnd.spKeyword.v3+json', 'target' => 'application/vnd.spTargetingClause.v3+json', 'campaign' => 'application/vnd.spCampaign.v3+json'];

/** Sponsored Brands: Keywords laufen über die ältere v3-Schnittstelle (GET/PUT /sb/keywords). */
function sb_kw_call(string $method, string $path, ?array $body, string $accept): array {
    $c = cfg();
    $ch = curl_init(API_BASE . $path);
    $h = ['Authorization: Bearer ' . token($c), 'Amazon-Advertising-API-ClientId: ' . $c['client_id'],
          'Amazon-Advertising-API-Scope: ' . $c['profile_id'], 'Accept: ' . $accept];
    $opt = [CURLOPT_CUSTOMREQUEST => $method, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 30];
    if ($body !== null) { $opt[CURLOPT_POSTFIELDS] = json_encode($body); $h[] = 'Content-Type: application/json'; }
    $opt[CURLOPT_HTTPHEADER] = $h;
    curl_setopt_array($ch, $opt);
    $resp = (string)curl_exec($ch); $code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    if ($code >= 300) fail('Amazon-API-Fehler ' . $code . ': ' . substr($resp, 0, 300), 502);
    $d = json_decode($resp, true);
    return is_array($d) ? $d : [];
}

/** Liest den aktuellen Wert (Gebot, Status oder TOS-%) und das Rohobjekt. */
function nr_cfg_path(): string { return __DIR__ . '/cron/nightrule_config.json'; }
/** Nachtregel-Zugehörigkeit einer SP-Anzeigengruppe: Regel-Schlüssel oder '' (keine). */
function nr_group_rule(string $id): string {
    $cfg = json_decode((string)@file_get_contents(nr_cfg_path()), true) ?: [];
    foreach ($cfg['rules'] ?? [] as $k => $r) if (in_array($id, array_map('strval', $r['sp_ad_groups'] ?? []), true)) return (string)$k;
    return '';
}
/** Sperre teilen mit cron/nightrule.php, solange ein Gebot gelesen und geschrieben wird (bis Skriptende). */
function nr_lock(): void {
    static $fh = null; if ($fh) return;
    $fh = fopen(dirname(nr_paths()[2]) . '/nightrule.lock', 'c');
    for ($i = 0; $fh && $i < 100; $i++) { if (flock($fh, LOCK_EX | LOCK_NB)) return; usleep(200000); }
    fail('Die Nachtregel stellt gerade Gebote um – bitte in einer Minute noch einmal', 503);
}
/** Ist das Gebot gerade von der Nachtregel/dem Raster verändert? → [Regel, Eintrag-Schlüssel, Eintrag, Prozent] */
function nr_active(array $a, ?float $cur): ?array {
    $k = ['keyword_bid' => 'kw:', 'target_bid' => 'tg:', 'sb_keyword_bid' => 'sb:'][$a['type'] ?? ''] ?? null; if (!$k || $cur === null) return null;
    $k .= $a['entity_id'];
    foreach (nr_read(nr_paths()[2]) as $rule => $st) {
        $it = $st['items'][$k] ?? null;
        if (($st['phase'] ?? '') === 'night' && !empty($st['live']) && $it && is_numeric($it['night']) && abs($cur - (float)$it['night']) < 0.005) return [$rule, $k, $it, (float)($st['pct'] ?? 0)];
    }
    return null;
}
/** Wie ads_current_raw, aber bei Geboten immer das Tagesgebot (auch wenn das Raster gerade senkt). */
function ads_current(array $a): array {
    [$v, $o] = ads_current_raw($a);
    if (str_ends_with($a['type'], '_bid') && ($n = nr_active($a, $v === null ? null : (float)$v))) $v = round((float)$n[2]['day'], 2);
    return [$v, $o];
}
/** Schreibt den neuen Wert; ist das Gebot gerade gesenkt, wird anteilig gesenkt geschrieben und das neue Tagesgebot gemerkt. */
function apply_value(array $a, $value, array $obj): void {
    if (!str_ends_with($a['type'], '_bid')) { apply_value_raw($a, $value, $obj); return; }
    nr_lock();
    $n = nr_active($a, isset($obj['bid']) ? (float)$obj['bid'] : null);
    if (!$n) { apply_value_raw($a, $value, $obj); return; }
    [$rule, $k, , $pct] = $n; $low = max(0.02, round((float)$value * (1 + $pct / 100), 2));
    apply_value_raw($a, $low, $obj);
    $p = nr_paths()[2]; $st = nr_read($p); $st[$rule]['items'][$k]['day'] = (float)$value; $st[$rule]['items'][$k]['night'] = $low; unset($st[$rule]['items'][$k]['prev']);
    file_put_contents($p . '.tmp', json_encode($st, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT)); rename($p . '.tmp', $p);
}
function ads_current_raw(array $a): array {
    $t = $a['type']; $id = (string)$a['entity_id'];
    if ($t === 'nightrule_group') return [nr_group_rule($id), []];
    if ($t === 'sb_keyword_bid') {
        $o = sb_kw_call('GET', '/sb/keywords/' . rawurlencode($id), null, 'application/vnd.sbkeyword.v3+json');
        if (empty($o['keywordId'])) fail('Objekt bei Amazon nicht gefunden', 404);
        return [isset($o['bid']) ? round((float)$o['bid'], 2) : null, $o];
    }
    if (str_starts_with($t, 'keyword')) {
        $r = ads('POST', '/sp/keywords/list', MEDIA['keyword'], ['keywordIdFilter' => ['include' => [$id]]]);
        $o = $r['keywords'][0] ?? null;
    } elseif (str_starts_with($t, 'target')) {
        $r = ads('POST', '/sp/targets/list', MEDIA['target'], ['targetIdFilter' => ['include' => [$id]]]);
        $o = $r['targetingClauses'][0] ?? null;
    } elseif ($t === 'ad_group_state') {
        $r = ads('POST', '/sp/adGroups/list', MEDIA['ad_group'], ['adGroupIdFilter' => ['include' => [$id]]]);
        $o = $r['adGroups'][0] ?? null;
    } else {
        $r = ads('POST', '/sp/campaigns/list', MEDIA['campaign'], ['campaignIdFilter' => ['include' => [$id]]]);
        $o = $r['campaigns'][0] ?? null;
    }
    if (!$o) fail('Objekt bei Amazon nicht gefunden', 404);
    if ($t === 'campaign_name') $v = (string)$o['name'];
    elseif (str_ends_with($t, '_bid')) {
        $v = isset($o['bid']) ? round((float)$o['bid'], 2) : null;
        if ($v === null && !empty($o['adGroupId'])) {   // ohne eigenes Gebot gilt das Standardgebot der Anzeigengruppe
            $g = ads('POST', '/sp/adGroups/list', MEDIA['ad_group'], ['adGroupIdFilter' => ['include' => [(string)$o['adGroupId']]]])['adGroups'][0] ?? [];
            if (isset($g['defaultBid'])) $v = round((float)$g['defaultBid'], 2);
        }
    }
    elseif (str_ends_with($t, '_state')) $v = strtolower((string)$o['state']);
    else { $v = 0; foreach ($o['dynamicBidding']['placementBidding'] ?? [] as $pb) if ($pb['placement'] === 'PLACEMENT_TOP') $v = (int)$pb['percentage']; }
    return [$v, $o];
}

/** Schreibt den neuen Wert zu Amazon. */
function apply_value_raw(array $a, $value, array $obj): void {
    $t = $a['type']; $id = (string)$a['entity_id'];
    if ($t === 'sb_keyword_bid') {
        $r = sb_kw_call('PUT', '/sb/keywords', [['keywordId' => (int)$id, 'adGroupId' => (int)($obj['adGroupId'] ?? $a['ad_group_id'] ?? 0),
            'campaignId' => (int)($obj['campaignId'] ?? $a['campaign_id'] ?? 0), 'bid' => (float)$value]], 'application/vnd.sbkeywordresponse.v3+json');
        if (($r[0]['code'] ?? '') !== 'SUCCESS') fail('Amazon hat abgelehnt: ' . json_encode($r[0] ?? $r, JSON_UNESCAPED_UNICODE), 502);
        return;
    }
    if ($t === 'nightrule_group') {
        $fh = fopen(nr_cfg_path(), 'c+'); if (!$fh || !flock($fh, LOCK_EX)) fail('Nachtregel-Konfiguration gesperrt', 503);
        $cfg = json_decode((string)stream_get_contents($fh), true) ?: [];
        foreach ($cfg['rules'] as $k => &$r) $r['sp_ad_groups'] = array_values(array_filter(array_map('strval', $r['sp_ad_groups'] ?? []), fn($g) => $g !== $id));
        unset($r);
        if ((string)$value !== '') $cfg['rules'][(string)$value]['sp_ad_groups'][] = $id;
        ftruncate($fh, 0); rewind($fh); fwrite($fh, json_encode($cfg, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT)); fflush($fh); flock($fh, LOCK_UN); fclose($fh);
        return;
    }
    if ($t === 'keyword_bid' || $t === 'keyword_state') {
        $k = ['keywordId' => $id] + ($t === 'keyword_bid' ? ['bid' => (float)$value] : ['state' => strtoupper((string)$value)]);
        $r = ads('PUT', '/sp/keywords', MEDIA['keyword'], ['keywords' => [$k]]);
        if (!empty($r['keywords']['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r['keywords']['error'], JSON_UNESCAPED_UNICODE), 502);
    } elseif ($t === 'target_bid' || $t === 'target_state') {
        $k = ['targetId' => $id] + ($t === 'target_bid' ? ['bid' => (float)$value] : ['state' => strtoupper((string)$value)]);
        $r = ads('PUT', '/sp/targets', MEDIA['target'], ['targetingClauses' => [$k]]);
        if (!empty($r['targetingClauses']['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r['targetingClauses']['error'], JSON_UNESCAPED_UNICODE), 502);
    } elseif ($t === 'campaign_state') {
        $r = ads('PUT', '/sp/campaigns', MEDIA['campaign'], ['campaigns' => [['campaignId' => $id, 'state' => strtoupper((string)$value)]]]);
        if (!empty($r['campaigns']['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r['campaigns']['error'], JSON_UNESCAPED_UNICODE), 502);
    } elseif ($t === 'ad_group_state') {
        $r = ads('PUT', '/sp/adGroups', MEDIA['ad_group'], ['adGroups' => [['adGroupId' => $id, 'state' => strtoupper((string)$value)]]]);
        if (!empty($r['adGroups']['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r['adGroups']['error'], JSON_UNESCAPED_UNICODE), 502);
    } elseif ($t === 'campaign_name') {
        $r = ads('PUT', '/sp/campaigns', MEDIA['campaign'], ['campaigns' => [['campaignId' => $id, 'name' => (string)$value]]]);
        if (!empty($r['campaigns']['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r['campaigns']['error'], JSON_UNESCAPED_UNICODE), 502);
    } else {
        $pbs = []; $found = false;
        foreach ($obj['dynamicBidding']['placementBidding'] ?? [] as $pb) {
            if ($pb['placement'] === 'PLACEMENT_TOP') { $pb['percentage'] = (int)$value; $found = true; }
            $pbs[] = ['placement' => $pb['placement'], 'percentage' => (int)$pb['percentage']];
        }
        if (!$found) $pbs[] = ['placement' => 'PLACEMENT_TOP', 'percentage' => (int)$value];
        $r = ads('PUT', '/sp/campaigns', MEDIA['campaign'], ['campaigns' => [['campaignId' => $id,
            'dynamicBidding' => ['strategy' => $obj['dynamicBidding']['strategy'] ?? 'LEGACY_FOR_SALES', 'placementBidding' => $pbs]]]]);
        if (!empty($r['campaigns']['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r['campaigns']['error'], JSON_UNESCAPED_UNICODE), 502);
    }
}

function same($a, $b): bool { if (is_string($a) && is_string($b) && !is_numeric($a)) return $a === $b; return is_numeric($a) && is_numeric($b) ? abs((float)$a - (float)$b) < 0.005 : strtolower((string)$a) === strtolower((string)$b); }

function validate(array $a, $value): mixed {
    if (!in_array($a['type'] ?? '', ALLOWED_TYPES, true)) fail('Aktionsart nicht erlaubt');
    if ($a['type'] === 'campaign_name') {
        $v = trim(preg_replace('/\s+/u', ' ', (string)$value));
        if ($v === '' || mb_strlen($v) > 128) fail('Kampagnenname muss 1–128 Zeichen lang sein');
        if (preg_match('/[<>]/', $v)) fail('Kampagnenname darf keine spitzen Klammern enthalten');
        return $v;
    }
    if ($a['type'] === 'nightrule_group') {
        $v = (string)$value; $cfg = json_decode((string)@file_get_contents(nr_cfg_path()), true) ?: [];
        if ($v !== '' && !isset($cfg['rules'][$v])) fail('Unbekannte Nachtregel ' . $v);
        if (!preg_match('/^\d+$/', (string)$a['entity_id'])) fail('Ungültige Anzeigengruppe');
        return $v;
    }
    $h = (int)date('G'); $ns = night_start(); if ($h < HOUR_FROM || $h >= $ns) fail('Ausführung nur zwischen 06:00 und ' . $ns . ':00 Uhr (Nachtregel)');
    if (str_ends_with($a['type'], '_bid')) {
        $v = round((float)str_replace(',', '.', (string)$value), 2);
        if ($v < BID_MIN || $v > BID_MAX) fail('Gebot muss zwischen 0,10 € und 3,00 € liegen');
        $old = (float)$a['old_value'];
        if ($old > 0 && abs($v - $old) / $old > MAX_BID_CHANGE + 1e-9) fail('Änderung größer als ±30 % – bitte in mehreren Schritten');
        return $v;
    }
    if (str_ends_with($a['type'], '_state')) { $v = strtolower((string)$value); if (!in_array($v, ['enabled', 'paused'], true)) fail('Status muss enabled oder paused sein'); return $v; }
    $v = (int)$value; if ($v < 0 || $v > TOS_MAX) fail('Top-of-Search-Aufschlag muss zwischen 0 und 200 % liegen'); return $v;
}


// ---------- Alle Kampagnen eines Artikels pausieren, morgens (Nachtregel-Lauf 06:00) wieder einschalten ----------
const SBC_MEDIA = 'application/vnd.sbcampaignresource.v4+json';
const SBG_MEDIA = 'application/vnd.sbadgroupresource.v4+json';
const SBA_MEDIA = 'application/vnd.sbadresource.v4+json';
function pa_path(): string { $d = __DIR__ . '/state'; if (!is_dir($d)) mkdir($d, 0775, true); return $d . '/pause_all.json'; }
function pa_read(): array { $p = pa_path(); return is_file($p) ? (json_decode((string)file_get_contents($p), true) ?: []) : []; }
function pa_write(array $d): void { file_put_contents(pa_path(), json_encode($d, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT)); }
/** ASIN → Artikel-Schlüssel (aus data/unit_costs.json, vom Tageslauf). */
function pa_asin_map(): array {
    $u = json_decode((string)@file_get_contents(__DIR__ . '/data/unit_costs.json'), true) ?: [];
    $m = [];
    foreach ($u['products'] ?? [] as $k => $v) foreach ($v['asins'] ?? [] as $a) $m[is_array($a) ? $a[0] : $a] = $k;
    return $m;
}
function pa_list(string $path, string $media, string $key, array $body): array {
    $out = []; $nt = null;
    for ($i = 0; $i < 50; $i++) {
        $b = $body; if ($nt) $b['nextToken'] = $nt;
        $r = ads('POST', $path, $media, $b); $out = array_merge($out, $r[$key] ?? []); $nt = $r['nextToken'] ?? null;
        if (!$nt) break;
    }
    return $out;
}
/** Aktive SP- und SB-Kampagnen, die nur Produkte dieses Artikels (bzw. seiner Familie, z. B. Kamin + Kamin 2er) bewerben. */
function pa_campaigns(string $key): array {
    $map = pa_asin_map(); if (!$map) fail('Artikelzuordnung fehlt (data/unit_costs.json)', 500);
    $byCamp = [];
    $pads = pa_list('/sp/productAds/list', 'application/vnd.spProductAd.v3+json', 'productAds', ['stateFilter' => ['include' => ['ENABLED']], 'maxResults' => 1000]);
    foreach ($pads as $a) $byCamp['sp:' . $a['campaignId']][] = (string)$a['asin'];
    $sbAds = pa_list('/sb/v4/ads/list', SBA_MEDIA, 'ads', ['stateFilter' => ['include' => ['ENABLED']], 'maxResults' => 100]);
    foreach ($sbAds as $a) foreach (($a['creative']['asins'] ?? []) as $x) $byCamp['sb:' . $a['campaignId']][] = (string)$x;
    $sp = []; $sb = []; $shared = [];
    foreach ($byCamp as $ck => $asins) {
        $keys = array_unique(array_map(fn($x) => $map[$x] ?? '?', $asins));
        if (!in_array($key, $keys, true)) continue;
        // streng: jede beworbene ASIN muss zu genau diesem Artikel gehören – sonst bleibt die Kampagne an
        $other = array_filter($keys, fn($k) => $k !== $key);
        $id = substr($ck, 3);
        if ($other) { $shared[] = $id; continue; }
        if (str_starts_with($ck, 'sp:')) $sp[] = $id; else $sb[] = $id;
    }
    $out = [];
    foreach (array_chunk($sp, 100) as $ch)
        foreach (pa_list('/sp/campaigns/list', MEDIA['campaign'], 'campaigns', ['campaignIdFilter' => ['include' => $ch], 'stateFilter' => ['include' => ['ENABLED']]]) as $c)
            $out[] = ['type' => 'sp', 'id' => (string)$c['campaignId'], 'name' => $c['name']];
    foreach (array_chunk($sb, 100) as $ch)
        foreach (pa_list('/sb/v4/campaigns/list', SBC_MEDIA, 'campaigns', ['campaignIdFilter' => ['include' => $ch], 'stateFilter' => ['include' => ['ENABLED']]]) as $c)
            $out[] = ['type' => 'sb', 'id' => (string)$c['campaignId'], 'name' => $c['name']];
    return [$out, count(array_unique($shared))];
}
function pa_set(array $camps, string $state): array {
    $ok = []; $err = [];
    $sp = array_values(array_filter($camps, fn($c) => $c['type'] === 'sp')); $sb = array_values(array_filter($camps, fn($c) => $c['type'] === 'sb'));
    foreach (array_chunk($sp, 100) as $ch) {
        $r = ads('PUT', '/sp/campaigns', MEDIA['campaign'], ['campaigns' => array_map(fn($c) => ['campaignId' => $c['id'], 'state' => $state], $ch)]);
        foreach ($r['campaigns']['success'] ?? [] as $x) $ok[] = (string)($x['campaignId'] ?? '');
        foreach ($r['campaigns']['error'] ?? [] as $x) $err[] = ($ch[$x['index']]['name'] ?? '?') . ': ' . json_encode($x['errors'] ?? $x, JSON_UNESCAPED_UNICODE);
    }
    foreach (array_chunk($sb, 10) as $ch) {
        $r = ads('PUT', '/sb/v4/campaigns', SBC_MEDIA, ['campaigns' => array_map(fn($c) => ['campaignId' => $c['id'], 'state' => $state], $ch)]);
        foreach ($r['campaigns']['success'] ?? [] as $x) $ok[] = (string)($x['campaignId'] ?? '');
        foreach ($r['campaigns']['error'] ?? [] as $x) $err[] = ($ch[$x['index']]['name'] ?? '?') . ': ' . json_encode($x['errors'] ?? $x, JSON_UNESCAPED_UNICODE);
    }
    return [$ok, $err];
}
function pa_resume_at(): string { $t = new DateTime(); if ((int)$t->format('G') >= 6) $t->modify('+1 day'); return $t->format('Y-m-d') . ' 06:00'; }

// ---------- Nachtregel (Einstellungen fürs Dashboard; ausgeführt wird sie von cron/nightrule.php) ----------
function nr_paths(): array { $d = __DIR__ . '/state'; if (!is_dir($d)) mkdir($d, 0775, true); return [__DIR__ . '/cron/nightrule_config.json', $d . '/nightrule_settings.json', $d . '/nightrule_state.json', $d . '/nightrule_log.json']; }
function nr_read(string $p): array { return is_file($p) ? (json_decode((string)file_get_contents($p), true) ?: []) : []; }
function nr_view(): array {
    [$cfgP, $setP, $stP, $logP] = nr_paths();
    $cfg = nr_read($cfgP); $set = nr_read($setP); $st = nr_read($stP);
    $rules = [];
    foreach ($cfg['rules'] ?? [] as $k => $r) {
        $m = ['enabled' => true, 'days' => [1, 2, 3, 4, 5, 6, 7]] + $r;
        foreach (['enabled', 'mode', 'pct', 'from_hour', 'to_hour', 'days', 'grid'] as $f) if (isset($set['rules'][$k][$f])) $m[$f] = $set['rules'][$k][$f];
        $rules[$k] = ['name' => $r['name'], 'enabled' => (bool)$m['enabled'], 'mode' => $m['mode'], 'pct' => $m['pct'], 'from_hour' => (int)$m['from_hour'],
            'to_hour' => (int)$m['to_hour'], 'days' => array_values(array_map('intval', $m['days'])),
            'ad_groups' => count($r['sp_ad_groups'] ?? []) + count($r['sb_ad_groups'] ?? []),
            'grid' => $m['grid'] ?? null, 'now_pct' => ($st[$k]['phase'] ?? 'day') === 'night' ? ($st[$k]['pct'] ?? null) : 0,
            'phase' => $st[$k]['phase'] ?? 'day', 'since' => $st[$k]['since'] ?? null, 'items' => isset($st[$k]['items']) ? count($st[$k]['items']) : null];
    }
    return ['ok' => true, 'live' => (bool)($set['live'] ?? $cfg['live'] ?? false), 'rules' => $rules,
        'log' => array_slice(array_reverse(nr_read($logP)), 0, 40), 'updated' => $set['updated'] ?? null];
}
function nr_save(array $in): void {
    [$cfgP, $setP] = nr_paths();
    $cfg = nr_read($cfgP); $set = nr_read($setP); $new = ['rules' => []];
    foreach (($in['rules'] ?? []) as $k => $r) {
        if (!isset($cfg['rules'][$k])) fail('Unbekannte Regel ' . $k);
        $mode = in_array($r['mode'] ?? '', ['bid', 'pause', 'grid'], true) ? $r['mode'] : fail('Art muss „Gebote senken“, „pausieren“ oder „Raster“ sein');
        $f = (int)($r['from_hour'] ?? -1); $t = (int)($r['to_hour'] ?? -1);
        if ($f < 0 || $f > 23 || $t < 0 || $t > 23 || $f === $t) fail($cfg['rules'][$k]['name'] . ': Uhrzeiten 0–23, Beginn und Ende verschieden');
        $days = array_values(array_unique(array_filter(array_map('intval', (array)($r['days'] ?? [])), fn($d) => $d >= 1 && $d <= 7))); sort($days);
        $pct = null;
        if ($mode === 'bid') { $pct = (int)round((float)($r['pct'] ?? 0)); if ($pct > -5 || $pct < -90) fail($cfg['rules'][$k]['name'] . ': Senkung zwischen 5 und 90 %'); }
        $grid = null;
        if (is_array($r['grid'] ?? null)) {
            $name = $cfg['rules'][$k]['name']; if (count($r['grid']) !== 7) fail($name . ': Raster braucht 7 Tage');
            foreach (array_values($r['grid']) as $i => $row) {
                if (!is_array($row) || count($row) !== 8) fail($name . ': Raster braucht 8 Zeitfenster je Tag');
                foreach (array_values($row) as $j => $v) { if (!is_numeric($v) || $v < -90 || $v > 30) fail($name . ': Werte im Raster zwischen −90 und +30 %'); $grid[$i][$j] = (int)round((float)$v); }
            }
        }
        if ($mode === 'grid' && !$grid) fail($cfg['rules'][$k]['name'] . ': Raster fehlt');
        $new['rules'][$k] = ['enabled' => !empty($r['enabled']), 'mode' => $mode, 'pct' => $pct, 'from_hour' => $f, 'to_hour' => $t, 'days' => $days] + ($grid ? ['grid' => $grid] : []);
    }
    $new['live'] = array_key_exists('live', $in) ? (bool)$in['live'] : (bool)($set['live'] ?? false);
    $new['updated'] = date('c');
    file_put_contents($setP, json_encode($new, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT), LOCK_EX);
}

// ---------- Platzierung & Gebotsstrategie je SP-Kampagne (Reiter „Platzierung“) ----------
const PL_STRAT = ['LEGACY_FOR_SALES', 'AUTO_FOR_SALES', 'MANUAL'];
const PL_KEYS = ['top' => 'PLACEMENT_TOP', 'product' => 'PLACEMENT_PRODUCT_PAGE', 'rest' => 'PLACEMENT_REST_OF_SEARCH'];
const PL_MAX = 900;
function pl_log_path(): string { $d = __DIR__ . '/state'; if (!is_dir($d)) mkdir($d, 0775, true); return $d . '/placement_log.json'; }
function pl_row(array $c): array {
    $pb = [];
    foreach ($c['dynamicBidding']['placementBidding'] ?? [] as $x) $pb[$x['placement']] = (int)$x['percentage'];
    $r = ['campaign_id' => (string)$c['campaignId'], 'name' => $c['name'], 'state' => strtolower($c['state']), 'portfolio_id' => (string)($c['portfolioId'] ?? ''),
        'targeting' => $c['targetingType'] ?? '', 'budget' => $c['budget']['budget'] ?? null, 'strategy' => $c['dynamicBidding']['strategy'] ?? 'LEGACY_FOR_SALES'];
    foreach (PL_KEYS as $k => $amz) $r[$k] = $pb[$amz] ?? 0;
    return $r;
}
function pl_view(): array {
    $rows = []; $next = null;
    do {
        $body = ['stateFilter' => ['include' => ['ENABLED']], 'maxResults' => 500] + ($next ? ['nextToken' => $next] : []);
        $r = ads('POST', '/sp/campaigns/list', MEDIA['campaign'], $body);
        foreach ($r['campaigns'] ?? [] as $c) $rows[] = pl_row($c);
        $next = $r['nextToken'] ?? null;
    } while ($next);
    $prod = [];
    $conf = json_decode((string)@file_get_contents(__DIR__ . '/config.json'), true) ?: [];
    foreach ($conf['products'] ?? [] as $p) if (!empty($p['portfolio_id'])) $prod[(string)$p['portfolio_id']] = $p['name'] ?? $p['key'];
    $log = is_file(pl_log_path()) ? (json_decode((string)file_get_contents(pl_log_path()), true) ?: []) : [];
    return ['ok' => true, 'campaigns' => $rows, 'products' => $prod, 'log' => array_slice(array_reverse($log), 0, 40)];
}
function pl_save(array $in): array {
    $cid = preg_replace('/\D/', '', (string)($in['campaign_id'] ?? ''));
    $st = (string)($in['strategy'] ?? '');
    if ($cid === '') fail('Kampagne fehlt');
    if (!in_array($st, PL_STRAT, true)) fail('Unbekannte Gebotsstrategie');
    $new = [];
    foreach (PL_KEYS as $k => $amz) {
        $v = $in[$k] ?? 0;
        if (!is_numeric($v) || (int)$v != $v || $v < 0 || $v > PL_MAX) fail('Aufschläge müssen ganze Zahlen zwischen 0 und ' . PL_MAX . ' % sein');
        $new[$k] = (int)$v;
    }
    $c = ads('POST', '/sp/campaigns/list', MEDIA['campaign'], ['campaignIdFilter' => ['include' => [$cid]]])['campaigns'][0] ?? null;
    if (!$c) fail('Kampagne bei Amazon nicht gefunden', 404);
    $before = pl_row($c);
    $pb = [];
    foreach (PL_KEYS as $k => $amz) $pb[] = ['placement' => $amz, 'percentage' => $new[$k]];
    $r = ads('PUT', '/sp/campaigns', MEDIA['campaign'], ['campaigns' => [['campaignId' => $cid, 'dynamicBidding' => ['strategy' => $st, 'placementBidding' => $pb]]]]);
    if (!empty($r['campaigns']['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r['campaigns']['error'], JSON_UNESCAPED_UNICODE), 502);
    $after = pl_row(ads('POST', '/sp/campaigns/list', MEDIA['campaign'], ['campaignIdFilter' => ['include' => [$cid]]])['campaigns'][0]);
    $log = is_file(pl_log_path()) ? (json_decode((string)file_get_contents(pl_log_path()), true) ?: []) : [];
    $pick = fn($x) => ['strategy' => $x['strategy'], 'top' => $x['top'], 'product' => $x['product'], 'rest' => $x['rest']];
    $log[] = ['ts' => date('c'), 'campaign_id' => $cid, 'name' => $after['name'], 'before' => $pick($before), 'after' => $pick($after)];
    file_put_contents(pl_log_path(), json_encode(array_slice($log, -500), JSON_UNESCAPED_UNICODE), LOCK_EX);
    return $after;
}

// ---------- Tests (Preisänderungen u. ä., Tab „🧪 Tests“; nur auf dem Server, nicht im Cloud-Abgleich) ----------
function tests_path(): string { $d = __DIR__ . '/state'; if (!is_dir($d)) mkdir($d, 0775, true); return $d . '/tests.json'; }
function tests_read(): array { $p = tests_path(); return is_file($p) ? (json_decode((string)file_get_contents($p), true) ?: []) : []; }
function tests_save(array $in): array {
    $t = $in['test'] ?? null; if (!is_array($t)) fail('Test fehlt');
    $str = fn($k, $n = 300) => mb_substr(trim(strip_tags((string)($t[$k] ?? ''))), 0, $n);
    $row = ['id' => preg_match('/^[a-z0-9-]{4,40}$/', (string)($t['id'] ?? '')) ? (string)$t['id'] : 't' . date('ymdHis') . substr(md5(uniqid('', true)), 0, 4),
            'title' => $str('title', 120), 'product' => $str('product', 20), 'variant' => $str('variant', 20), 'kind' => $str('kind', 30),
            'before' => $str('before', 60), 'after' => $str('after', 60), 'start' => $str('start', 10), 'end' => $str('end', 10),
            'expected' => $str('expected', 400), 'notes' => $str('notes', 1500), 'keywords' => $str('keywords', 300),
            'status' => in_array($t['status'] ?? '', ['läuft', 'abgeschlossen', 'verworfen'], true) ? $t['status'] : 'läuft',
            'verdict' => $str('verdict', 600)];
    if ($row['title'] === '' || !preg_match('/^\d{4}-\d{2}-\d{2}$/', $row['start'])) fail('Titel und Startdatum (JJJJ-MM-TT) sind nötig');
    if ($row['end'] !== '' && !preg_match('/^\d{4}-\d{2}-\d{2}$/', $row['end'])) fail('Enddatum bitte als JJJJ-MM-TT');
    $all = tests_read(); $found = false;
    foreach ($all as $i => $x) if (($x['id'] ?? '') === $row['id']) { $row['created'] = $x['created'] ?? date('c'); $all[$i] = $row; $found = true; }
    if (!$found) { $row['created'] = date('c'); $all[] = $row; }
    file_put_contents(tests_path(), json_encode(array_values($all), JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT), LOCK_EX);
    return $all;
}

// ---------- Routing ----------
if ($_SERVER['REQUEST_METHOD'] === 'GET') {
    if (($_GET['action'] ?? '') === 'state') out(['ok' => true, 'log' => log_read(), 'reasons' => (object)pr_read()]);
    if (($_GET['action'] ?? '') === 'changes') out(['ok' => true, 'changes' => changes()]);
    if (($_GET['action'] ?? '') === 'nightrule') out(nr_view());
    if (($_GET['action'] ?? '') === 'placements') out(pl_view());
    if (($_GET['action'] ?? '') === 'tests') out(['ok' => true, 'tests' => tests_read()]);
    if (($_GET['action'] ?? '') === 'pause_status') out(['ok' => true, 'paused' => pa_read()]);
    fail('Unbekannte Anfrage');
}
$in = json_decode((string)file_get_contents('php://input'), true) ?: [];
$op = $in['action'] ?? ''; $id = (string)($in['id'] ?? '');
if ($op === 'nightrule_save') { nr_save($in); out(nr_view()); }
if ($op === 'placement_save') out(['ok' => true, 'campaign' => pl_save($in)]);
if ($op === 'tests_save') out(['ok' => true, 'tests' => tests_save($in)]);
if ($op === 'pause_all' || $op === 'resume_all') {
    $key = (string)($in['product'] ?? ''); if (!preg_match('/^[a-z0-9]+$/', $key)) fail('Artikel fehlt');
    $all = pa_read();
    if ($op === 'pause_all') {
        if (!empty($all[$key])) fail('Die Kampagnen dieses Artikels sind schon pausiert');
        [$camps, $shared] = pa_campaigns($key);
        if (!$camps) fail('Keine aktiven Kampagnen gefunden, die nur diesen Artikel bewerben');
        if (!empty($in['preview'])) out(['ok' => true, 'preview' => $camps, 'shared_skipped' => $shared]);
        // nur genau die Kampagnen, die in der Vorschau bestätigt wurden (und weiterhin nur diesen Artikel bewerben)
        $want = array_map('strval', (array)($in['ids'] ?? []));
        if (!$want) fail('Bitte zuerst die Vorschau bestätigen');
        $camps = array_values(array_filter($camps, fn($c) => in_array($c['id'], $want, true)));
        if (!$camps) fail('Die bestätigten Kampagnen sind nicht mehr aktiv');
        [$ok, $err] = pa_set($camps, $op === 'pause_all' ? 'PAUSED' : 'ENABLED');
        $done = array_values(array_filter($camps, fn($c) => in_array($c['id'], $ok, true)));
        if ($done) { $all[$key] = ['at' => date('Y-m-d H:i'), 'resume_at' => pa_resume_at(), 'campaigns' => $done, 'shared_skipped' => $shared]; pa_write($all); }
        out(['ok' => (bool)$done, 'paused' => count($done), 'errors' => $err, 'shared_skipped' => $shared, 'entry' => $all[$key] ?? null]);
    }
    if (empty($all[$key])) fail('Nichts pausiert');
    [$ok, $err] = pa_set($all[$key]['campaigns'], 'ENABLED');
    $left = array_values(array_filter($all[$key]['campaigns'], fn($c) => !in_array($c['id'], $ok, true)));
    if ($left) $all[$key]['campaigns'] = $left; else unset($all[$key]);
    pa_write($all);
    out(['ok' => !$left, 'enabled' => count($ok), 'errors' => $err]);
}
if ($op === 'pause_reason') {   // Grund nachträglich ändern (nur vorhandene Einträge)
    $k = (string)($in['key'] ?? ''); $e = pr_input($in);
    if (!$e || !isset(pr_read()[$k])) fail('Kein Pausier-Grund zu diesem Eintrag');
    pr_set([$k => $e]); out(['ok' => true, 'reasons' => (object)pr_read()]);
}
if ($op === 'tests_delete') {
    $all = array_values(array_filter(tests_read(), fn($x) => ($x['id'] ?? '') !== $id));
    file_put_contents(tests_path(), json_encode($all, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT), LOCK_EX);
    out(['ok' => true, 'tests' => $all]);
}
$a = find_action($id);
$log = log_read()[$id] ?? [];

// ---------- Exact-Kampagne aus gut laufendem Suchbegriff anlegen ----------
const EX_BID_MIN = 0.20; const EX_BID_MAX = 2.00; const EX_BUDGET_MIN = 5; const EX_BUDGET_MAX = 30;
const MEDIA_ADG = 'application/vnd.spAdGroup.v3+json';
const MEDIA_PA = 'application/vnd.spProductAd.v3+json';
const MEDIA_NEG = 'application/vnd.spNegativeKeyword.v3+json';

function ok_id(array $r, string $key, string $idField, string $what): string {
    $s = $r[$key]['success'][0][$idField] ?? null;
    if (!$s) fail($what . ' konnte nicht angelegt werden: ' . json_encode($r[$key]['error'] ?? $r, JSON_UNESCAPED_UNICODE), 502);
    return (string)$s;
}
function exact_exists(string $text): ?string {
    $r = ads('POST', '/sp/keywords/list', MEDIA['keyword'], ['matchTypeFilter' => ['EXACT'], 'stateFilter' => ['include' => ['ENABLED', 'PAUSED']],
        'keywordTextFilter' => ['queryTermMatchType' => 'EXACT_MATCH', 'include' => [$text]]]);
    // Nur aktive Exact-Keywords in aktiven Kampagnen zählen als Dublette
    $ids = [];
    foreach ($r['keywords'] ?? [] as $k)
        if (mb_strtolower($k['keywordText']) === mb_strtolower($text) && strtoupper($k['state']) === 'ENABLED') $ids[] = (string)$k['campaignId'];
    if (!$ids) return null;
    $c = ads('POST', '/sp/campaigns/list', MEDIA['campaign'], ['campaignIdFilter' => ['include' => array_values(array_unique($ids))]]);
    foreach ($c['campaigns'] ?? [] as $camp) if (strtoupper($camp['state']) === 'ENABLED') return (string)$camp['campaignId'];
    return null;
}

// ---------- Marken-Wächter: Suchbegriff als negativ exakt in die Marken-Kampagne ----------
const MEDIA_CNEG = 'application/vnd.spCampaignNegativeKeyword.v3+json';
if (($a['type'] ?? '') === 'add_negative') {
    $text = trim((string)($a['keyword_text'] ?? ''));
    if ($text === '' || empty($a['campaign_id'])) fail('Ungültige Aktion');
    if ($op === 'reject') {
        if (($log['status'] ?? '') === 'executed') fail('Bereits ausgeführt – bitte „Rückgängig“ nutzen');
        out(['ok' => true, 'entry' => log_write($id, ['status' => 'rejected', 'message' => 'abgelehnt'])]);
    }
    if ($op === 'execute') {
        if (($log['status'] ?? '') === 'executed') fail('Bereits ausgeführt');
        $r = ads('POST', '/sp/campaignNegativeKeywords', MEDIA_CNEG, ['campaignNegativeKeywords' => [['campaignId' => (string)$a['campaign_id'], 'keywordText' => $text, 'matchType' => 'NEGATIVE_EXACT', 'state' => 'ENABLED']]]);
        $nid = $r['campaignNegativeKeywords']['success'][0]['campaignNegativeKeywordId'] ?? null;
        if (!$nid) fail('Amazon hat abgelehnt: ' . json_encode($r['campaignNegativeKeywords']['error'] ?? $r, JSON_UNESCAPED_UNICODE), 502);
        out(['ok' => true, 'entry' => log_write($id, ['status' => 'executed', 'value' => 'negativ exakt', 'previous' => null, 'created' => ['negative_id' => (string)$nid],
            'message' => '„' . $text . '“ negativ exakt in ' . ($a['campaign_name'] ?? 'Kampagne')])]);
    }
    if ($op === 'undo') {
        if (($log['status'] ?? '') !== 'executed') fail('Nur ausgeführte Aktionen können zurückgenommen werden');
        $nid = $log['created']['negative_id'] ?? '';
        if ($nid !== '') ads('POST', '/sp/campaignNegativeKeywords/delete', MEDIA_CNEG, ['campaignNegativeKeywordIdFilter' => ['include' => [$nid]]]);
        out(['ok' => true, 'entry' => log_write($id, ['status' => 'undone', 'message' => 'Negativ-Keyword entfernt'])]);
    }
    fail('Unbekannte Aktion');
}

if (($a['type'] ?? '') === 'create_exact') {
    $text = trim((string)$a['keyword_text']);
    if ($text === '' || preg_match('/^b0[a-z0-9]{8}$/i', $text)) fail('Ungültiger Suchbegriff');
    if ($op === 'check') out(['ok' => true, 'exists_in_campaign' => exact_exists($text)]);
    if ($op === 'reject') {
        if (($log['status'] ?? '') === 'executed') fail('Bereits ausgeführt – bitte „Rückgängig“ nutzen');
        out(['ok' => true, 'entry' => log_write($id, ['status' => 'rejected', 'message' => 'abgelehnt'])]);
    }
    if ($op === 'execute') {
        if (($log['status'] ?? '') === 'executed') fail('Bereits ausgeführt');
        $bid = round((float)str_replace(',', '.', (string)($in['bid'] ?? $a['new_value']['bid'])), 2);
        $budget = round((float)str_replace(',', '.', (string)($in['budget'] ?? $a['new_value']['budget'])), 2);
        if ($bid < EX_BID_MIN || $bid > EX_BID_MAX) fail('Gebot muss zwischen 0,20 € und 2,00 € liegen');
        if ($budget < EX_BUDGET_MIN || $budget > EX_BUDGET_MAX) fail('Tagesbudget muss zwischen 5 € und 30 € liegen');
        if ($c = exact_exists($text)) fail('Für „' . $text . '“ gibt es bereits ein Exact-Keyword (Kampagne ' . $c . ') – nichts angelegt', 409);

        $camp = ['name' => $a['campaign_name'], 'targetingType' => 'MANUAL', 'state' => 'ENABLED', 'startDate' => date('Y-m-d'),
            'budget' => ['budgetType' => 'DAILY', 'budget' => $budget],
            'dynamicBidding' => ['strategy' => 'LEGACY_FOR_SALES', 'placementBidding' => []]];
        if (!empty($a['portfolio_id'])) $camp['portfolioId'] = (string)$a['portfolio_id'];
        $created = [];
        $cid = ok_id(ads('POST', '/sp/campaigns', MEDIA['campaign'], ['campaigns' => [$camp]]), 'campaigns', 'campaignId', 'Kampagne');
        $created['campaign_id'] = $cid;
        log_write($id, ['status' => 'partial', 'created' => $created, 'message' => 'Kampagne angelegt, weitere Schritte laufen']);
        $agid = ok_id(ads('POST', '/sp/adGroups', MEDIA_ADG, ['adGroups' => [['campaignId' => $cid, 'name' => $a['campaign_name'], 'defaultBid' => $bid, 'state' => 'ENABLED']]]), 'adGroups', 'adGroupId', 'Anzeigengruppe');
        $created['ad_group_id'] = $agid;
        $created['product_ad_id'] = ok_id(ads('POST', '/sp/productAds', MEDIA_PA, ['productAds' => [['campaignId' => $cid, 'adGroupId' => $agid, 'sku' => $a['sku'], 'state' => 'ENABLED']]]), 'productAds', 'adId', 'Produktanzeige');
        $created['keyword_id'] = ok_id(ads('POST', '/sp/keywords', MEDIA['keyword'], ['keywords' => [['campaignId' => $cid, 'adGroupId' => $agid, 'keywordText' => $text, 'matchType' => 'EXACT', 'bid' => $bid, 'state' => 'ENABLED']]]), 'keywords', 'keywordId', 'Keyword');
        $negMsg = '';
        if (!empty($a['source_campaign_id']) && !empty($a['source_ad_group_id'])) {
            $r = ads('POST', '/sp/negativeKeywords', MEDIA_NEG, ['negativeKeywords' => [['campaignId' => (string)$a['source_campaign_id'], 'adGroupId' => (string)$a['source_ad_group_id'], 'keywordText' => $text, 'matchType' => 'NEGATIVE_EXACT', 'state' => 'ENABLED']]]);
            $nid = $r['negativeKeywords']['success'][0]['negativeKeywordId'] ?? null;
            if ($nid) { $created['negative_keyword_id'] = (string)$nid; $negMsg = ', negativ exakt in ' . ($a['source_campaign_name'] ?? 'Quellkampagne'); }
            else $negMsg = ' (Negativ-Keyword in der Quellkampagne konnte nicht gesetzt werden)';
        }
        out(['ok' => true, 'entry' => log_write($id, ['status' => 'executed', 'value' => ['bid' => $bid, 'budget' => $budget], 'created' => $created,
            'message' => 'Exact-Kampagne angelegt (' . number_format($bid, 2, ',', '') . ' €, ' . number_format($budget, 0, ',', '') . ' €/Tag)' . $negMsg])]);
    }
    if ($op === 'undo') {
        if (($log['status'] ?? '') !== 'executed') fail('Nur ausgeführte Aktionen können zurückgenommen werden');
        $cr = $log['created'] ?? [];
        if (!empty($cr['campaign_id'])) ads('PUT', '/sp/campaigns', MEDIA['campaign'], ['campaigns' => [['campaignId' => $cr['campaign_id'], 'state' => 'PAUSED']]]);
        if (!empty($cr['negative_keyword_id'])) ads('POST', '/sp/negativeKeywords/delete', MEDIA_NEG, ['negativeKeywordIdFilter' => ['include' => [$cr['negative_keyword_id']]]]);
        out(['ok' => true, 'entry' => log_write($id, ['status' => 'undone', 'message' => 'Neue Kampagne pausiert, Negativ-Keyword in der Quellkampagne entfernt'])]);
    }
    fail('Unbekannte Aktion');
}

// ---------- Kampagne ein-/ausschalten (aus der Kampagnen-Tabelle) ----------
// id = Kampagnennamen-Aktion (…-cn<campaignId>) → nur Kampagnen, die im Tool vorkommen. Protokoll unter <id>-st.
// "paused": Kampagne pausieren. "enabled": Kampagne einschalten und – falls angegeben – Anzeigengruppe und
// Keyword/Target dieser Zeile ebenfalls einschalten (sonst bliebe die Zeile trotz aktiver Kampagne aus).
// Sponsored Brands (Banner + Video): alle Keywords teilen sich eine Kampagne → immer nur dieses eine Keyword schalten.
// Ist Kampagne oder Anzeigengruppe aus, meldet die Antwort das mit parent_off + Zahl der aktiven Keywords. Erst nach Rückfrage (with_parent) werden sie
// mit eingeschaltet, weil dann auch alle anderen aktiven Keywords dort laufen.
if ($op === 'toggle' && ($a['type'] ?? '') === 'sb_keyword_bid') {
    $v = strtolower((string)($in['value'] ?? ''));
    if (!in_array($v, ['enabled', 'paused'], true)) fail('Status muss enabled oder paused sein');
    $why = $v === 'paused' ? pr_input($in) : null;
    $kid = (string)$a['entity_id'];
    if ((string)($in['keyword_id'] ?? '') !== $kid) fail('Keyword passt nicht zur Aktion – bitte Seite neu laden');
    [, $o] = ads_current($a);
    $prev = strtolower((string)($o['state'] ?? ''));
    if ($prev === 'archived') fail('Keyword ist archiviert und kann nicht mehr eingeschaltet werden');
    if ($prev !== $v) {
        $r = sb_kw_call('PUT', '/sb/keywords', [['keywordId' => (int)$kid, 'adGroupId' => (int)$o['adGroupId'], 'campaignId' => (int)$o['campaignId'], 'state' => $v]], 'application/vnd.sbkeywordresponse.v3+json');
        if (($r[0]['code'] ?? '') !== 'SUCCESS') fail('Amazon hat abgelehnt: ' . json_encode($r[0] ?? $r, JSON_UNESCAPED_UNICODE), 502);
    }
    $msg = $prev !== $v ? 'Keyword' . ($v === 'enabled' ? ' eingeschaltet' : ' pausiert') : ($v === 'enabled' ? 'war schon aktiv' : 'war schon pausiert');
    // Protokoll sofort schreiben: die Änderung ist bei Amazon schon drin, auch wenn die Prüfung danach scheitert
    $entry = log_write($id . '-st-k' . $kid, ['status' => 'executed', 'value' => $v, 'previous' => $prev, 'message' => $msg]);
    if ($v === 'enabled') pr_set(['k' . $kid => null]); elseif ($why) pr_set(['k' . $kid => $why + ['at' => date('Y-m-d H:i')]]);
    $warn = ''; $off = []; $n = 0;
    if ($v === 'enabled') {
        $c = ads('POST', '/sb/v4/campaigns/list', SBC_MEDIA, ['campaignIdFilter' => ['include' => [(string)$o['campaignId']]]])['campaigns'][0] ?? null;
        if ($c && strtoupper((string)$c['state']) !== 'ENABLED') $off[] = 'die Kampagne';
        $g = ads('POST', '/sb/v4/adGroups/list', SBG_MEDIA, ['adGroupIdFilter' => ['include' => [(string)$o['adGroupId']]]])['adGroups'][0] ?? null;
        if ($g && strtoupper((string)$g['state']) !== 'ENABLED') $off[] = 'die Anzeigengruppe';
        if ($off && !empty($in['with_parent'])) {
            foreach (['die Anzeigengruppe' => ['/sb/v4/adGroups', SBG_MEDIA, 'adGroups', 'adGroupId'], 'die Kampagne' => ['/sb/v4/campaigns', SBC_MEDIA, 'campaigns', 'campaignId']] as $what => [$path, $media, $k, $idk]) {
                if (!in_array($what, $off, true)) continue;
                $r = ads('PUT', $path, $media, [$k => [[$idk => (string)$o[$idk], 'state' => 'ENABLED']]]);
                if (empty($r[$k]['success'])) fail('Amazon hat abgelehnt (' . $what . '): ' . json_encode($r[$k]['error'] ?? $r, JSON_UNESCAPED_UNICODE), 502);
            }
            $entry = log_write($id . '-st-k' . $kid, ['status' => 'executed', 'value' => $v, 'previous' => $prev, 'message' => $msg . ', ' . implode(' und ', $off) . ' mit eingeschaltet']);
            $off = [];
        }
        if ($off) {
            $all = sb_kw_call('GET', '/sb/keywords?stateFilter=enabled&count=1000&adGroupIdFilter=' . rawurlencode((string)$o['adGroupId']), null, 'application/vnd.sbkeyword.v3.2+json');
            $n = count(array_filter($all, 'is_array'));
            $warn = 'Das Keyword ist an, läuft aber noch nicht: Bei Amazon ist ' . implode(' und ', $off) . ' pausiert.';
        }
    }
    out(['ok' => true, 'entry' => $entry, 'warn' => $warn, 'parent_off' => $off, 'keywords_on' => $n]);
}
if ($op === 'toggle') {
    if (($a['type'] ?? '') !== 'campaign_name') fail('Nur für Kampagnen');
    $v = strtolower((string)($in['value'] ?? ''));
    if (!in_array($v, ['enabled', 'paused'], true)) fail('Status muss enabled oder paused sein');
    $why = $v === 'paused' ? pr_input($in) : null;
    $cid = (string)$a['campaign_id'];
    $c = ads('POST', '/sp/campaigns/list', MEDIA['campaign'], ['campaignIdFilter' => ['include' => [$cid]]])['campaigns'][0] ?? null;
    if (!$c) fail('Kampagne bei Amazon nicht gefunden', 404);
    $prev = strtolower((string)$c['state']); $done = [];
    if ($prev === 'archived') fail('Kampagne ist archiviert und kann nicht mehr eingeschaltet werden');
    $put = function (string $path, string $media, string $key, array $obj) {
        $r = ads('PUT', $path, $media, [$key => [$obj]]);
        if (!empty($r[$key]['error'])) fail('Amazon hat abgelehnt: ' . json_encode($r[$key]['error'], JSON_UNESCAPED_UNICODE), 502);
    };
    $kid = preg_replace('/\D/', '', (string)($in['keyword_id'] ?? '')); $tid = preg_replace('/\D/', '', (string)($in['target_id'] ?? ''));
    // Zeile mit Keyword/Target: nur dieses Keyword/Target schalten, nie die ganze Kampagne pausieren
    if ($kid !== '' || $tid !== '') {
        if ($kid !== '') {
            $o = ads('POST', '/sp/keywords/list', MEDIA['keyword'], ['keywordIdFilter' => ['include' => [$kid]], 'stateFilter' => ['include' => ['ENABLED', 'PAUSED', 'ARCHIVED']]])['keywords'][0] ?? null;
            $what = 'Keyword'; $path = '/sp/keywords'; $media = MEDIA['keyword']; $key = 'keywords'; $idf = ['keywordId' => $kid]; $rid = 'k' . $kid;
        } else {
            $o = ads('POST', '/sp/targets/list', MEDIA['target'], ['targetIdFilter' => ['include' => [$tid]], 'stateFilter' => ['include' => ['ENABLED', 'PAUSED', 'ARCHIVED']]])['targetingClauses'][0] ?? null;
            $what = 'Target'; $path = '/sp/targets'; $media = MEDIA['target']; $key = 'targetingClauses'; $idf = ['targetId' => $tid]; $rid = 't' . $tid;
        }
        if (!$o || (string)$o['campaignId'] !== $cid) fail($what . ' gehört nicht zu dieser Kampagne');
        $prevT = strtolower((string)$o['state']);
        if ($prevT === 'archived') fail($what . ' ist archiviert und kann nicht mehr eingeschaltet werden');
        if ($prevT !== $v) { $put($path, $media, $key, $idf + ['state' => strtoupper($v)]); $done[] = $what; }
        if ($v === 'enabled') {   // läuft nur, wenn Anzeigengruppe und Kampagne auch an sind
            $g = ads('POST', '/sp/adGroups/list', MEDIA_ADG, ['adGroupIdFilter' => ['include' => [(string)$o['adGroupId']]]])['adGroups'][0] ?? null;
            if ($g && strtoupper($g['state']) === 'PAUSED') { $put('/sp/adGroups', MEDIA_ADG, 'adGroups', ['adGroupId' => (string)$o['adGroupId'], 'state' => 'ENABLED']); $done[] = 'Anzeigengruppe'; }
            if ($prev === 'paused') { $put('/sp/campaigns', MEDIA['campaign'], 'campaigns', ['campaignId' => $cid, 'state' => 'ENABLED']); $done[] = 'Kampagne'; }
        }
        $msg = $done ? implode(', ', $done) . ($v === 'enabled' ? ' eingeschaltet' : ' pausiert') : ($v === 'enabled' ? 'war schon aktiv' : 'war schon pausiert');
        $entry = log_write($id . '-st-' . $rid, ['status' => 'executed', 'value' => $v, 'previous' => $prevT, 'message' => $msg]);
        if ($v === 'enabled' && $prev === 'paused') log_write($id . '-st', ['status' => 'executed', 'value' => 'enabled', 'previous' => 'paused', 'message' => 'Kampagne eingeschaltet (mit ' . $what . ')']);
        if ($v === 'enabled') pr_set([$rid => null, 'c' . $cid => null]); elseif ($why) pr_set([$rid => $why + ['at' => date('Y-m-d H:i')]]);
        out(['ok' => true, 'entry' => $entry]);
    }
    if ($v === 'enabled') {
        $agid = null;
        if ($kid !== '') {
            $k = ads('POST', '/sp/keywords/list', MEDIA['keyword'], ['keywordIdFilter' => ['include' => [$kid]]])['keywords'][0] ?? null;
            if (!$k || (string)$k['campaignId'] !== $cid) fail('Keyword gehört nicht zu dieser Kampagne');
            $agid = (string)$k['adGroupId'];
            if (strtoupper($k['state']) === 'PAUSED') { $put('/sp/keywords', MEDIA['keyword'], 'keywords', ['keywordId' => $kid, 'state' => 'ENABLED']); $done[] = 'Keyword'; }
        } elseif ($tid !== '') {
            $t = ads('POST', '/sp/targets/list', MEDIA['target'], ['targetIdFilter' => ['include' => [$tid]]])['targetingClauses'][0] ?? null;
            if (!$t || (string)$t['campaignId'] !== $cid) fail('Target gehört nicht zu dieser Kampagne');
            $agid = (string)$t['adGroupId'];
            if (strtoupper($t['state']) === 'PAUSED') { $put('/sp/targets', MEDIA['target'], 'targetingClauses', ['targetId' => $tid, 'state' => 'ENABLED']); $done[] = 'Target'; }
        }
        if ($agid) {
            $g = ads('POST', '/sp/adGroups/list', MEDIA_ADG, ['adGroupIdFilter' => ['include' => [$agid]]])['adGroups'][0] ?? null;
            if ($g && strtoupper($g['state']) === 'PAUSED') { $put('/sp/adGroups', MEDIA_ADG, 'adGroups', ['adGroupId' => $agid, 'state' => 'ENABLED']); $done[] = 'Anzeigengruppe'; }
        }
    }
    if ($prev !== $v) { $put('/sp/campaigns', MEDIA['campaign'], 'campaigns', ['campaignId' => $cid, 'state' => strtoupper($v)]); array_unshift($done, 'Kampagne'); }
    $msg = $done ? implode(', ', $done) . ($v === 'enabled' ? ' eingeschaltet' : ' pausiert') : ($v === 'enabled' ? 'war schon aktiv' : 'war schon pausiert');
    if ($v === 'enabled') pr_set(['c' . $cid => null]); elseif ($why) pr_set(['c' . $cid => $why + ['at' => date('Y-m-d H:i')]]);
    out(['ok' => true, 'entry' => log_write($id . '-st', ['status' => 'executed', 'value' => $v, 'previous' => $prev, 'message' => $msg])]);
}

if ($op === 'check') { [$cur] = ads_current($a); out(['ok' => true, 'current' => $cur, 'expected_old' => $a['old_value']]); }

if ($op === 'reject') {
    if (($log['status'] ?? '') === 'executed') fail('Bereits ausgeführt – bitte „Rückgängig“ nutzen');
    out(['ok' => true, 'entry' => log_write($id, ['status' => 'rejected', 'message' => 'abgelehnt'])]);
}

// Inline-Gebote aus der Ranking-Tabelle dürfen mehrfach angepasst werden: Basis ist dann der zuletzt gesetzte Wert
$inline = !empty($a['inline']) && in_array($a['type'] ?? '', ['keyword_bid', 'target_bid', 'sb_keyword_bid', 'campaign_name'], true);
if ($inline && in_array($log['status'] ?? '', ['executed', 'undone'], true) && isset($log['value'])) $a['old_value'] = $log['value'];

if (in_array($op, ['execute', 'undo'], true) && str_ends_with((string)($a['type'] ?? ''), '_bid')) nr_lock();   // vor dem ersten Lesen, damit das Raster nicht dazwischen umstellt
if ($op === 'execute') {
    if (!$inline && ($log['status'] ?? '') === 'executed') fail('Bereits ausgeführt');
    // Inline-Gebote: dasselbe Keyword kann in mehreren Zeilen stehen (eigene Aktionen) – Basis ist immer der aktuelle Wert bei Amazon
    if ($inline && $a['type'] !== 'campaign_name') { [$cur0] = ads_current($a); if ($cur0 !== null && $cur0 !== '') $a['old_value'] = $cur0; }
    $v = validate($a, $in['value'] ?? $a['new_value']);
    $prk = ['keyword_state' => 'k', 'target_state' => 't', 'campaign_state' => 'c'][$a['type']] ?? null;
    $why = $prk && $v === 'paused' ? pr_input($in) : null;
    if ($inline && same($v, $a['old_value'])) fail($a['type'] === 'campaign_name' ? 'Name unverändert' : 'Gebot unverändert');
    [$cur, $obj] = ads_current($a);
    if (!same($cur, $a['old_value'])) {
        log_write($id, ['status' => 'drift', 'message' => 'Aktueller Wert bei Amazon (' . $cur . ') weicht vom erwarteten (' . $a['old_value'] . ') ab – nichts geändert']);
        fail('Aktueller Wert bei Amazon ist ' . $cur . ' statt ' . $a['old_value'] . ' – nichts geändert. Bitte den nächsten Tagesreport abwarten.', 409);
    }
    apply_value($a, $v, $obj);
    [$after] = ads_current($a);
    if ($prk && ($why || $v === 'enabled')) pr_set([$prk . $a['entity_id'] => $why ? $why + ['at' => date('Y-m-d H:i')] : null]);
    out(['ok' => true, 'entry' => log_write($id, ['status' => 'executed', 'value' => $v, 'previous' => $cur, 'confirmed' => $after, 'message' => 'ausgeführt: ' . $cur . ' → ' . $after])]);
}

if ($op === 'undo') {
    if (($log['status'] ?? '') !== 'executed') fail('Nur ausgeführte Aktionen können zurückgenommen werden');
    $h = (int)date('G'); $ns = night_start(); if ($a['type'] !== 'campaign_name' && ($h < HOUR_FROM || $h >= $ns)) fail('Rücknahme nur zwischen 06:00 und ' . $ns . ':00 Uhr');
    [$cur, $obj] = ads_current($a);
    if (!same($cur, $log['value'])) fail('Wert wurde inzwischen anderweitig geändert (' . $cur . ') – keine Rücknahme', 409);
    apply_value($a, $log['previous'], $obj);
    [$after] = ads_current($a);
    if ($log['previous'] === 'enabled' && ($prk = ['keyword_state' => 'k', 'target_state' => 't', 'campaign_state' => 'c'][$a['type']] ?? null)) pr_set([$prk . $a['entity_id'] => null]);
    out(['ok' => true, 'entry' => log_write($id, ['status' => 'undone', 'value' => $after, 'message' => 'zurückgenommen: ' . $cur . ' → ' . $after])]);
}
fail('Unbekannte Aktion');
