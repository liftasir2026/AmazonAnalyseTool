<?php
/**
 * Profit-Check per Button (Server-Lauf, ohne Mac): heutiger Stand je Artikel.
 *
 * GET  profit_live.php?action=status  → letzter Stand (state/profit_live.json)
 * POST profit_live.php {action:"start"} → Werbe-Report bei Amazon anfordern, Bestellungen holen, Zwischenstand rechnen
 * POST profit_live.php {action:"poll"}  → Werbe-Report abfragen; wenn fertig: Werbekosten übernehmen, Bestellungen auffrischen
 *
 * Umsatz und Einheiten: Amazon-Bestellungen von heute (SP-API Orders, Status Pending/Unshipped/Shipped).
 *   Ausstehende Bestellungen ohne Preis werden mit dem 14-Tage-Durchschnittspreis bewertet.
 * Werbekosten: Amazon Ads Report spAdvertisedProduct für heute (dauert bei Amazon oft 20–40 Min.).
 * USt, Rabatte, Provision, FBA-Gebühr, Wareneinsatz: Sätze aus Sellerboard 14 T. (data/unit_costs.json, Tageslauf).
 * Der Gewinn ist damit eine Hochrechnung; der 14-Uhr-Lauf mit Sellerboard bleibt die genaue Zahl.
 * POST profit_live.php {action:"ads"}   → neu rechnen, weil ein neuer Kostenbericht da ist (state/ads_report.json, cron/ads_report.php); ruft die Seite selbst auf
 * Ändert nichts bei Amazon. Zugriff: liegt unter /tools/ und damit hinter dem Tools-Login.
 */
declare(strict_types=1);
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
date_default_timezone_set('Europe/Berlin');
ini_set('serialize_precision', '-1');
ini_set('display_errors', '0');
set_time_limit(120);

const ADS_API = 'https://advertising-api-eu.amazon.com';
const SP_API = 'https://sellingpartnerapi-eu.amazon.com';
const REPORT_MAX_MIN = 60;      // danach gilt der Werbe-Report als gescheitert
const ORDERS_EVERY_SEC = 120;   // getOrders ist stark limitiert: höchstens alle 2 Min. neu holen
const ITEMS_PER_CALL = 25;      // Bestellpositionen je Aufruf (Limit 0,5/s, Burst 30)

function out(array $d, int $code = 200): void { http_response_code($code); echo json_encode($d, JSON_UNESCAPED_UNICODE); exit; }
function fail(string $msg, int $code = 400): void { out(['ok' => false, 'error' => $msg], $code); }

function state_dir(): string { $d = __DIR__ . '/state'; if (!is_dir($d)) mkdir($d, 0775, true); return $d; }
function jread(string $p): array { return is_file($p) ? (json_decode((string)file_get_contents($p), true) ?: []) : []; }
function jwrite(string $p, array $d): void { file_put_contents($p, json_encode($d, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT), LOCK_EX); }

function cfg_from(array $paths, string $what): array {
    foreach ($paths as $p) if (is_file($p)) return require $p;
    fail($what . '-Zugang nicht gefunden', 500);
}
function cfg_ads(): array { return cfg_from([__DIR__ . '/../campaign/all-inkl-cron/config.php', __DIR__ . '/../AmazonCampaignTool/all-inkl-cron/config.php'], 'Amazon-Ads'); }
function cfg_sp(): array { return cfg_from([__DIR__ . '/../inventory/all-inkl-cron/config.php', __DIR__ . '/../AmazonInventoryTool/all-inkl-cron/config.php'], 'Amazon-SP-API'); }

function http(string $method, string $url, array $headers, ?string $body = null, int $timeout = 30): array {
    $ch = curl_init($url);
    $o = [CURLOPT_CUSTOMREQUEST => $method, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => $timeout, CURLOPT_HTTPHEADER => $headers];
    if ($body !== null) $o[CURLOPT_POSTFIELDS] = $body;
    curl_setopt_array($ch, $o);
    $resp = (string)curl_exec($ch); $code = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);
    return [$code, $resp];
}
function lwa(array $c): string {
    static $cache = [];
    if (isset($cache[$c['client_id']])) return $cache[$c['client_id']];
    [$code, $b] = http('POST', 'https://api.amazon.com/auth/o2/token', [], http_build_query(['grant_type' => 'refresh_token', 'refresh_token' => $c['refresh_token'], 'client_id' => $c['client_id'], 'client_secret' => $c['client_secret']]));
    $d = json_decode($b, true);
    if ($code !== 200 || empty($d['access_token'])) throw new RuntimeException('Amazon-Anmeldung fehlgeschlagen (' . $code . ')');
    return $cache[$c['client_id']] = $d['access_token'];
}

// ---------- Werbekosten (Amazon Ads Report) ----------
function ads_req(string $method, string $path, ?array $body = null, string $media = 'application/json'): array {
    $c = cfg_ads();
    return http($method, ADS_API . $path, ['Authorization: Bearer ' . lwa($c), 'Amazon-Advertising-API-ClientId: ' . $c['client_id'],
        'Amazon-Advertising-API-Scope: ' . $c['profile_id'], 'Content-Type: ' . $media], $body === null ? null : json_encode($body));
}
function report_create(string $day): string {
    $body = ['name' => 'profit-live-' . $day . '-' . time(), 'startDate' => $day, 'endDate' => $day,
        'configuration' => ['adProduct' => 'SPONSORED_PRODUCTS', 'groupBy' => ['advertiser'], 'reportTypeId' => 'spAdvertisedProduct',
            'timeUnit' => 'SUMMARY', 'format' => 'GZIP_JSON', 'columns' => ['advertisedAsin', 'impressions', 'clicks', 'cost', 'purchases7d', 'sales7d']]];
    [$code, $b] = ads_req('POST', '/reporting/reports', $body, 'application/vnd.createasyncreportrequest.v3+json');
    if ($code < 300) return (string)(json_decode($b, true)['reportId'] ?? '');
    // 425 = gleicher Report schon angefordert (z. B. vom 14-Uhr-Lauf); Amazon nennt dessen ID
    if ($code === 425 && preg_match('/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/', $b, $m)) return $m[0];
    throw new RuntimeException('Werbe-Report konnte nicht angefordert werden (' . $code . ')');
}
function sb_report_create(string $day): string {
    $body = ['name' => 'profit-live-sb-' . $day . '-' . time(), 'startDate' => $day, 'endDate' => $day,
        'configuration' => ['adProduct' => 'SPONSORED_BRANDS', 'groupBy' => ['campaign'], 'reportTypeId' => 'sbCampaigns',
            'timeUnit' => 'SUMMARY', 'format' => 'GZIP_JSON', 'columns' => ['campaignId', 'clicks', 'cost', 'purchases', 'sales']]];
    [$code, $b] = ads_req('POST', '/reporting/reports', $body, 'application/vnd.createasyncreportrequest.v3+json');
    if ($code < 300) return (string)(json_decode($b, true)['reportId'] ?? '');
    if ($code === 425 && preg_match('/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/', $b, $m)) return $m[0];
    throw new RuntimeException('SB-Werbe-Report konnte nicht angefordert werden (' . $code . ')');
}
/** Sponsored Brands/Video: null = noch nicht fertig, sonst [Artikel-Key => {cost, clicks, sales}]; Kampagne→Artikel aus data/sb_daily.json */
function sb_report_fetch(string $id): ?array {
    [$code, $b] = ads_req('GET', '/reporting/reports/' . rawurlencode($id));
    if ($code >= 300) throw new RuntimeException('SB-Report-Status fehlgeschlagen (' . $code . ')');
    $st = json_decode($b, true) ?: [];
    if (($st['status'] ?? '') === 'FAILED') throw new RuntimeException('SB-Report bei Amazon fehlgeschlagen: ' . ($st['failureReason'] ?? ''));
    if (($st['status'] ?? '') !== 'COMPLETED') return null;
    [$c2, $gz] = http('GET', (string)$st['url'], [], null, 60);
    $rows = $c2 === 200 ? json_decode((string)gzdecode($gz), true) : null;
    if (!is_array($rows)) throw new RuntimeException('SB-Report konnte nicht geladen werden');
    $mp = jread(__DIR__ . '/data/sb_daily.json')['campaigns'] ?? [];
    $outp = [];
    foreach ($rows as $x) {
        $k = $mp[(string)($x['campaignId'] ?? '')]['key'] ?? null; if (!$k) continue;
        $o = $outp[$k] ?? ['cost' => 0.0, 'clicks' => 0, 'sales' => 0.0];
        $o['cost'] += (float)($x['cost'] ?? 0); $o['clicks'] += (int)($x['clicks'] ?? 0); $o['sales'] += (float)($x['sales'] ?? 0);
        $outp[$k] = $o;
    }
    return $outp;
}
/** null = noch nicht fertig, sonst [asin => {cost, clicks, orders, sales}] */
function report_fetch(string $id): ?array {
    [$code, $b] = ads_req('GET', '/reporting/reports/' . rawurlencode($id));
    if ($code >= 300) throw new RuntimeException('Werbe-Report-Status fehlgeschlagen (' . $code . ')');
    $st = json_decode($b, true) ?: [];
    if (($st['status'] ?? '') === 'FAILED') throw new RuntimeException('Werbe-Report bei Amazon fehlgeschlagen: ' . ($st['failureReason'] ?? ''));
    if (($st['status'] ?? '') !== 'COMPLETED') return null;
    [$c2, $gz] = http('GET', (string)$st['url'], [], null, 60);
    $rows = $c2 === 200 ? json_decode((string)gzdecode($gz), true) : null;
    if (!is_array($rows)) throw new RuntimeException('Werbe-Report konnte nicht geladen werden');
    $outp = [];
    foreach ($rows as $x) {
        $a = $x['advertisedAsin'] ?? ''; if ($a === '') continue;
        $o = $outp[$a] ?? ['cost' => 0.0, 'clicks' => 0, 'orders' => 0, 'sales' => 0.0];
        $o['cost'] += (float)($x['cost'] ?? 0); $o['clicks'] += (int)($x['clicks'] ?? 0);
        $o['orders'] += (int)($x['purchases7d'] ?? 0); $o['sales'] += (float)($x['sales7d'] ?? 0);
        $outp[$a] = $o;
    }
    return $outp;
}

// ---------- Umsatz/Einheiten (SP-API Orders) ----------
/** Aktualisiert state/profit_orders.json; gibt [orders, offene Positionsabrufe] zurück. */
function orders_refresh(string $day, bool $force): array {
    $p = state_dir() . '/profit_orders.json';
    $cache = jread($p);
    if (($cache['date'] ?? '') !== $day) $cache = ['date' => $day, 'listed_at' => 0, 'orders' => []];
    $c = cfg_sp(); $tok = lwa($c);
    $h = ['x-amz-access-token: ' . $tok];
    if ($force || time() - (int)$cache['listed_at'] >= ORDERS_EVERY_SEC) {
        $since = (new DateTime($day . ' 00:00:00', new DateTimeZone('Europe/Berlin')))->setTimezone(new DateTimeZone('UTC'))->format('Y-m-d\TH:i:s\Z');
        $next = null; $pages = 0;
        do {
            $q = $next ? ['NextToken' => $next, 'MarketplaceIds' => $c['marketplace_id']]
                       : ['MarketplaceIds' => $c['marketplace_id'], 'CreatedAfter' => $since, 'OrderStatuses' => 'Pending,Unshipped,PartiallyShipped,Shipped'];
            [$code, $b] = http('GET', SP_API . '/orders/v0/orders?' . http_build_query($q), $h);
            if ($code === 429) break;  // Liste beim nächsten Abruf vervollständigen
            if ($code !== 200) {
                $det = (string)(json_decode($b, true)['errors'][0]['details'] ?? '');
                throw new RuntimeException(str_contains($det, 'secret') && str_contains($det, 'expired')
                    ? 'Bestellungen: SP-API-Zugang abgelaufen – das LWA-Client-Secret der App muss in Seller Central erneuert werden'
                    : 'Bestellungen konnten nicht geladen werden (' . $code . ')');
            }
            $pl = json_decode($b, true)['payload'] ?? [];
            foreach ($pl['Orders'] ?? [] as $o) {
                $id = $o['AmazonOrderId']; $old = $cache['orders'][$id] ?? null;
                $keep = $old && ($old['status'] ?? '') === ($o['OrderStatus'] ?? '');
                $cache['orders'][$id] = ['status' => $o['OrderStatus'] ?? '', 'items' => $keep ? ($old['items'] ?? null) : null, 'items_at' => $keep ? ($old['items_at'] ?? 0) : 0];
            }
            $next = $pl['NextToken'] ?? null; $pages++;
        } while ($next && $pages < 10);
        $cache['listed_at'] = time();
    }
    // Positionen nachladen: zuerst Bestellungen ohne Positionen, dann ausstehende (Preis fehlt oft noch) höchstens alle 10 Min.
    $todo = [];
    foreach ($cache['orders'] as $id => $o) {
        if ($o['items'] === null) $todo[] = [0, $id];
        elseif ($o['status'] === 'Pending' && time() - (int)($o['items_at'] ?? 0) >= 600) $todo[] = [1, $id];
    }
    usort($todo, fn($x, $y) => $x[0] <=> $y[0]);
    foreach (array_slice($todo, 0, ITEMS_PER_CALL) as [, $id]) {
        $url = SP_API . '/orders/v0/orders/' . rawurlencode($id) . '/orderItems';
        [$code, $b] = http('GET', $url, $h);
        if ($code === 429) { sleep(2); [$code, $b] = http('GET', $url, $h); }
        if ($code === 429) break;  // Limit erreicht: Rest beim nächsten Abruf
        if ($code !== 200) continue;
        $items = [];
        foreach (json_decode($b, true)['payload']['OrderItems'] ?? [] as $it) {
            $items[] = ['asin' => $it['ASIN'] ?? '', 'qty' => (int)($it['QuantityOrdered'] ?? 0),
                'price' => isset($it['ItemPrice']['Amount']) ? (float)$it['ItemPrice']['Amount'] : null,
                'promo' => (float)($it['PromotionDiscount']['Amount'] ?? 0)];
        }
        $cache['orders'][$id]['items'] = $items;
        $cache['orders'][$id]['items_at'] = time();
    }
    jwrite($p, $cache);
    $missing = count(array_filter($cache['orders'], fn($o) => $o['items'] === null));
    return [$cache['orders'], $missing];
}

// ---------- Rechnen ----------
function metrics(array $s): array {
    $net = $s['sales'] + $s['vat'] + $s['cogs'] + $s['promo'] + $s['commission'] + $s['fba_fee'] + $s['ads'];
    $r = fn($v) => round($v, 2);
    return ['sales' => $r($s['sales']), 'units' => (int)round($s['units']), 'vat' => $r($s['vat']), 'cogs' => $r($s['cogs']), 'promo' => $r($s['promo']),
        'commission' => $r($s['commission']), 'fba_fee' => $r($s['fba_fee']), 'ads' => $r($s['ads']), 'net' => $r($net),
        'before_ads' => $r($net - $s['ads']), 'margin' => $s['sales'] ? round($net / $s['sales'] * 100, 1) : null,
        'estimated_units' => (int)($s['est_units'] ?? 0)];
}
function compute(string $day, array $orders, ?array $ads, array $uc, array $latest, ?array $sb = null): array {
    $per = [];  // asin => units, sales, promo, est_units
    // Bestellungen ohne Preis (noch „Pending“) mit dem AKTUELLEN Preis bewerten, nicht mit dem 14-Tage-Schnitt
    // (der enthält Angebots- und Altpreise): 1. Preis heutiger Bestellungen derselben ASIN, 2. Ø-Preis des letzten Tages
    // laut Amazon Sales & Traffic (data/sp_sessions_cache.json), 3. 14-Tage-Schnitt aus unit_costs.json.
    $cur = [];
    $cache = jread(__DIR__ . '/data/sp_sessions_cache.json')['days'] ?? [];
    ksort($cache);
    foreach ($cache as $dd) foreach ($dd as $v) if (!empty($v['asin']) && ($v['units'] ?? 0) > 0) $cur[$v['asin']] = round($v['sales'] / $v['units'], 2);
    $seen = [];
    foreach ($orders as $o) foreach ($o['items'] ?? [] as $it) if ($it['price'] !== null && $it['qty'] > 0) $seen[$it['asin']][] = $it['price'] / $it['qty'];
    foreach ($seen as $a => $ps) { sort($ps); $cur[$a] = round($ps[intdiv(count($ps), 2)], 2); }
    foreach ($orders as $o) foreach ($o['items'] ?? [] as $it) {
        $a = $it['asin']; $u = $uc['asins'][$a] ?? null;
        if ($u && isset($cur[$a])) $u['price'] = $cur[$a];
        $x = $per[$a] ?? ['units' => 0, 'sales' => 0.0, 'promo' => 0.0, 'est_units' => 0];
        $x['units'] += $it['qty'];
        if ($it['price'] !== null) { $x['sales'] += $it['price']; $x['promo'] += $it['promo']; }
        elseif ($u && $u['price']) { $x['sales'] += $it['qty'] * $u['price']; $x['promo'] += $it['qty'] * $u['price'] * $u['promo_rate']; $x['est_units'] += $it['qty']; }
        $per[$a] = $x;
    }
    $lp = []; foreach ($latest['products'] ?? [] as $p) $lp[$p['key']] = $p;
    $d = new DateTime($day); $wd = (int)$d->format('N') - 1; $mon = (clone $d)->modify('-' . $wd . ' days')->format('Y-m-d'); $rest = 6 - $wd;
    $res = [];
    foreach ($uc['products'] as $key => $pc) {
        $calc = function (array $asins) use ($per, $uc, $ads) {
            $s = ['sales' => 0.0, 'units' => 0, 'vat' => 0.0, 'cogs' => 0.0, 'promo' => 0.0, 'commission' => 0.0, 'fba_fee' => 0.0, 'ads' => 0.0, 'est_units' => 0];
            $clk = 0; $asl = 0.0;
            foreach ($asins as $a) {
                $x = $per[$a] ?? null; $u = $uc['asins'][$a] ?? null;
                if ($x) {
                    $s['sales'] += $x['sales']; $s['units'] += $x['units']; $s['promo'] -= $x['promo']; $s['est_units'] += $x['est_units'];
                    if ($u) {
                        $s['vat'] -= $x['sales'] * $u['vat_rate']; $s['commission'] -= $x['sales'] * $u['comm_rate'];
                        $s['fba_fee'] -= $x['units'] * $u['fba_unit']; $s['cogs'] -= $x['units'] * $u['cogs_unit'];
                    }
                }
                if ($ads !== null && isset($ads[$a])) { $s['ads'] -= $ads[$a]['cost']; $clk += $ads[$a]['clicks']; $asl += $ads[$a]['sales']; }
            }
            $m = metrics($s);
            $m['ads_amazon'] = $ads !== null ? $m['ads'] : null;
            $m['ads_sellerboard'] = null;
            $m['ad_clicks'] = $ads !== null ? $clk : null;
            $m['ad_sales'] = $ads !== null ? round($asl, 2) : null;
            return $m;
        };
        $asins = array_map(fn($v) => $v[0], $pc['asins']);
        $m = $calc($asins);
        $m['variants'] = array_map(fn($v) => array_merge($calc([$v[0]]), ['asin' => $v[0], 'label' => $v[1]]), $pc['asins']);
        // Sponsored Brands/Video gehören zum Artikel, nicht zu einer Variante → nur in der Artikelsumme
        if ($sb !== null && isset($sb[$key]) && $m['ads_amazon'] !== null) {
            $c = round($sb[$key]['cost'], 2);
            $m['ads_sp'] = $m['ads_amazon']; $m['ads_sb'] = -$c;
            $m['ads_amazon'] = round($m['ads_amazon'] - $c, 2); $m['ads'] = $m['ads_amazon'];
            $m['net'] = round($m['net'] - $c, 2);
            if (!empty($m['sales'])) { $m['margin'] = round($m['net'] / $m['sales'] * 100, 1); $m['tacos'] = round(abs($m['ads_amazon']) / $m['sales'] * 100, 1); }
            if (!empty($m['units'])) $m['net_per_unit'] = round($m['net'] / $m['units'], 2);
            $m['ad_clicks'] += $sb[$key]['clicks']; $m['ad_sales'] = round($m['ad_sales'] + $sb[$key]['sales'], 2);
        }
        $pf = $lp[$key]['profit'] ?? []; $w = $pf['w'] ?? null; $p14 = $pf['14'] ?? null;
        $week = null;
        if ($w && ($w['from'] ?? '') === $mon) { $wn = (float)$w['net']; $ws = (float)$w['sales']; }
        elseif ($wd === 0) { $wn = 0.0; $ws = 0.0; }
        else { $wn = null; }
        if ($wn !== null) {
            $week = ['from' => $mon, 'to' => $day, 'net' => round($wn + $m['net'], 2), 'sales' => round($ws + $m['sales'], 2)];
            if ($p14) { $week['fc_net'] = round($week['net'] + $p14['net'] / 14 * $rest, 2); $week['fc_sales'] = round($week['sales'] + $p14['sales'] / 14 * $rest, 2); $week['rest_days'] = $rest; }
        }
        $m['week'] = $week;
        $res[$key] = $m;
    }
    return $res;
}


// ---------- Werbekosten in Echtzeit (Budget-Auslastung je Kampagne, Amazon aktualisiert sie laufend) ----------
// Ausgaben heute je Kampagne = Tagesbudget × Auslastung %. SP-Kampagne → Artikel über die beworbenen ASINs,
// SB/Video-Kampagne → Artikel über data/sb_daily.json (Tageslauf). Nicht zuordenbare Kosten zählen nur in der Summe.
function ads_json(string $method, string $path, array $body, string $media): array {
    $c = cfg_ads();
    for ($try = 1; ; $try++) {
        [$code, $b] = http($method, ADS_API . $path, ['Authorization: Bearer ' . lwa($c), 'Amazon-Advertising-API-ClientId: ' . $c['client_id'],
            'Amazon-Advertising-API-Scope: ' . $c['profile_id'], 'Content-Type: ' . $media, 'Accept: ' . $media], json_encode($body), 45);
        if (($code === 429 || $code >= 500) && $try < 5) { sleep(3 * $try); continue; }
        break;
    }
    if ($code >= 300) throw new RuntimeException('Amazon Ads ' . $path . ': HTTP ' . $code);
    return json_decode($b, true) ?: [];
}
function ads_list(string $path, string $media, string $key, array $body): array {
    $out = []; $nt = null;
    do {
        $b = $body + ['maxResults' => 1000]; if ($nt) $b['nextToken'] = $nt;
        $r = ads_json('POST', $path, $b, $media); $out = array_merge($out, $r[$key] ?? []); $nt = $r['nextToken'] ?? null;
    } while ($nt);
    return $out;
}
require_once __DIR__ . '/cron/usage_today.php';
function live_spend(array $uc): array {
    $asinKey = [];
    foreach ($uc['products'] ?? [] as $k => $pc) foreach ($pc['asins'] as $v) $asinKey[$v[0]] = $k;
    // auch pausierte Kampagnen: was heute vor dem Pausieren ausgegeben wurde, zählt mit (nur Auslastung mit Stand von heute)
    $sp = ads_list('/sp/campaigns/list', 'application/vnd.spCampaign.v3+json', 'campaigns', ['stateFilter' => ['include' => ['ENABLED', 'PAUSED']], 'includeExtendedDataFields' => true, 'maxResults' => 500]);
    $bud = $lu = $rows = []; foreach ($sp as $c) { $id = (string)$c['campaignId']; $bud[$id] = (float)$c['budget']['budget']; $lu[$id] = $c['extendedData']['lastUpdateDateTime'] ?? null; }
    $votes = [];
    foreach (ads_list('/sp/productAds/list', 'application/vnd.spProductAd.v3+json', 'productAds', ['stateFilter' => ['include' => ['ENABLED', 'PAUSED']]]) as $a) {
        $k = $asinKey[$a['asin'] ?? ''] ?? null; if (!$k) continue;
        $votes[(string)$a['campaignId']][$k] = ($votes[(string)$a['campaignId']][$k] ?? 0) + 1;
    }
    $res = ['sp' => [], 'sb' => [], 'unassigned' => 0.0, 'as_of' => null];
    $add = function (string $kind, ?string $k, float $cost, ?string $ts) use (&$res) {
        if ($k) $res[$kind][$k] = round(($res[$kind][$k] ?? 0) + $cost, 2); else $res['unassigned'] = round($res['unassigned'] + $cost, 2);
        if ($ts && (!$res['as_of'] || $ts > $res['as_of'])) $res['as_of'] = $ts;
    };
    foreach (array_chunk(array_keys($bud), 100) as $ids) {
        $r = ads_json('POST', '/sp/campaigns/budget/usage', ['campaignIds' => array_map('strval', $ids)], 'application/vnd.spcampaignbudgetusage.v1+json');
        foreach ($r['success'] ?? [] as $x) {
            $id = (string)$x['campaignId']; $v = $votes[$id] ?? [];
            arsort($v); $rows[$id] = [$bud[$id] * (float)$x['budgetUsagePercent'] / 100, $x['usageUpdatedTimestamp'] ?? null, $lu[$id] ?? null]; $of[$id] = ['sp', $v ? (string)array_key_first($v) : null];
        }
    }
    $map = jread(__DIR__ . '/data/sb_daily.json')['campaigns'] ?? [];
    $sb = ads_list('/sb/v4/campaigns/list', 'application/vnd.sbcampaignresource.v4+json', 'campaigns', ['stateFilter' => ['include' => ['ENABLED', 'PAUSED']], 'maxResults' => 100, 'includeExtendedDataFields' => true]);
    $sbud = []; foreach ($sb as $c) { $id = (string)$c['campaignId']; $sbud[$id] = (float)$c['budget']; $lu[$id] = $c['extendedData']['lastUpdateDate'] ?? null; }
    foreach (array_chunk(array_keys($sbud), 100) as $ids) {
        $r = ads_json('POST', '/sb/campaigns/budget/usage', ['campaignIds' => array_map('strval', $ids)], 'application/vnd.sbcampaignbudgetusage.v1+json');
        foreach ($r['success'] ?? [] as $x) { $id = (string)$x['campaignId']; $rows[$id] = [$sbud[$id] * (float)$x['budgetUsagePercent'] / 100, $x['usageUpdatedTimestamp'] ?? null, $lu[$id] ?? null]; $of[$id] = ['sb', $map[$id]['key'] ?? null]; }
    }
    foreach (usage_today(__DIR__, $rows) as $id => $v) $add($of[$id][0], $of[$id][1], $v, $rows[$id][1]);   // ohne alte, neu gestempelte Werte
    return $res;
}
/** Artikelwerte auf die Echtzeit-Werbekosten umstellen (Varianten behalten die Report-Werte). */
function apply_live(array $products, array $live): array {
    foreach ($products as $k => &$m) {
        $cost = ($live['sp'][$k] ?? 0) + ($live['sb'][$k] ?? 0);
        $old = $m['ads_amazon'] !== null ? abs((float)$m['ads_amazon']) : 0.0;
        $m['net'] = round($m['net'] + $old - $cost, 2);
        $m['ads_amazon'] = -round($cost, 2); $m['ads'] = $m['ads_amazon'];
        $m['ads_sp'] = -round($live['sp'][$k] ?? 0, 2); $m['ads_sb'] = -round($live['sb'][$k] ?? 0, 2);
        if (!empty($m['sales'])) { $m['margin'] = round($m['net'] / $m['sales'] * 100, 1); $m['tacos'] = round($cost / $m['sales'] * 100, 1); }
        if (!empty($m['units'])) $m['net_per_unit'] = round($m['net'] / $m['units'], 2);
        if (!empty($m['week'])) { $m['week']['net'] = round($m['week']['net'] + $old - $cost, 2); if (isset($m['week']['fc_net'])) $m['week']['fc_net'] = round($m['week']['fc_net'] + $old - $cost, 2); }
    }
    return $products;
}

/** Ein Schritt: Bestellungen holen, Werbe-Report prüfen, Ergebnis rechnen und speichern. */
function step(array $st, bool $fresh): array {
    $day = date('Y-m-d');
    $uc = jread(__DIR__ . '/data/unit_costs.json');
    if (empty($uc['asins'])) throw new RuntimeException('Stückkosten fehlen (data/unit_costs.json kommt aus dem Tageslauf)');
    $latest = jread(__DIR__ . '/data/latest.json');
    $errs = [];
    try { [$orders, $missing] = orders_refresh($day, $fresh); }
    catch (Throwable $e) { $orders = []; $missing = 0; $errs[] = $e->getMessage(); }
    $ads = $st['ads_raw'] ?? null;
    if ($ads === null && !empty($st['report_id'])) {
        try { $ads = report_fetch($st['report_id']); }
        catch (Throwable $e) { $st['ads_error'] = $e->getMessage(); $st['report_id'] = null; }
    }
    $sb = $st['sb_raw'] ?? null;
    if ($sb === null && !empty($st['sb_report_id'])) {
        try { $sb = sb_report_fetch($st['sb_report_id']); }
        catch (Throwable $e) { $st['sb_error'] = $e->getMessage(); $st['sb_report_id'] = null; }
    }
    $age = (time() - (int)$st['started_ts']) / 60;
    if ($sb === null && !empty($st['sb_report_id']) && $age > REPORT_MAX_MIN) { $st['sb_error'] = 'SB-Report nach ' . REPORT_MAX_MIN . ' Min. nicht fertig'; $st['sb_report_id'] = null; }
    $st['sb_raw'] = $sb;
    if ($ads === null && !empty($st['report_id']) && $age > REPORT_MAX_MIN) { $st['ads_error'] = 'Werbe-Report nach ' . REPORT_MAX_MIN . ' Min. nicht fertig'; $st['report_id'] = null; }
    $st['ads_raw'] = $ads;
    $st['status'] = ($ads === null && !empty($st['report_id'])) || ($sb === null && !empty($st['sb_report_id'])) || $missing > 0 ? 'running' : 'done';
    $st['generated'] = date('d.m.Y H:i');
    $st['date'] = $day;
    $st['ads_source'] = $ads !== null ? ($sb !== null ? 'Amazon Ads API (SP + SB)' : 'Amazon Ads API (nur SP)') : 'offen';
    $st['sales_source'] = 'Amazon-Bestellungen';
    $st['orders'] = count($orders);
    $st['orders_missing'] = $missing;
    $st['errors'] = $errs;
    $st['orders_ok'] = !$errs;
    $st['unit_costs_from'] = ($uc['from'] ?? '') . '–' . ($uc['to'] ?? '');
    $st['products'] = compute($day, $orders, $ads, $uc, $latest, $sb);
    try {
        $live = live_spend($uc);
        $st['products'] = apply_live($st['products'], $live);
        $st['sb_unassigned'] = $live['unassigned'];
        $rep = jread(__DIR__ . '/state/ads_report.json'); $rep = ($rep['day'] ?? '') === $day && isset($rep['sp']) ? $rep : [];
        $st['ads_report_at'] = $rep['at'] ?? null; $st['ads_report_from'] = $rep['from']['sp'] ?? null;
        $st['ads_source'] = $rep ? 'Amazon Ads API (SP + SB)' : 'Amazon Budget-Auslastung (Echtzeit, SP + SB)';
        $st['ads_as_of'] = $live['as_of'] ? (new DateTime($live['as_of']))->setTimezone(new DateTimeZone('Europe/Berlin'))->format('H:i') : null;
    } catch (Throwable $e) { $errs[] = 'Echtzeit-Werbekosten: ' . $e->getMessage(); $st['errors'] = $errs; }
    // Fertig, sobald die Bestellungen da sind – auf die langsamen Werbe-Reports (nur Klicks/Werbeumsatz) nicht mehr warten
    if ($missing === 0) $st['status'] = 'done';
    jwrite(state_dir() . '/profit_live.json', $st);
    return $st;
}
function public_view(array $st): array { unset($st['ads_raw'], $st['report_id'], $st['sb_raw'], $st['sb_report_id']); $st['ok'] = true; return $st; }

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$in = $method === 'POST' ? (json_decode((string)file_get_contents('php://input'), true) ?: []) : $_GET;
$action = (string)($in['action'] ?? 'status');
$sp = state_dir() . '/profit_live.json';

if ($action === 'status') {
    $st = jread($sp); $rep = jread(state_dir() . '/ads_report.json');
    out(($st ? public_view($st) : ['ok' => true, 'status' => 'none']) + ['report_at' => ($rep['day'] ?? '') === date('Y-m-d') && isset($rep['sp']) ? ($rep['at'] ?? null) : null]);
}
if ($method !== 'POST') fail('POST erwartet', 405);

$lock = fopen(state_dir() . '/profit_live.lock', 'c');
if (!flock($lock, LOCK_EX | LOCK_NB)) { $st = jread($sp); out(($st ? public_view($st) : ['ok' => true]) + ['busy' => true]); }

try {
    $st = jread($sp);
    $running = ($st['date'] ?? '') === date('Y-m-d') && ($st['status'] ?? '') === 'running';
    if ($action === 'start' && !$running) {
        $st = ['started' => date('d.m.Y H:i'), 'started_ts' => time(), 'ads_raw' => null, 'ads_error' => null, 'report_id' => null];
        try { $st['report_id'] = report_create(date('Y-m-d')); }
        catch (Throwable $e) { $st['ads_error'] = $e->getMessage(); }
        try { $st['sb_report_id'] = sb_report_create(date('Y-m-d')); }
        catch (Throwable $e) { $st['sb_error'] = $e->getMessage(); }
        out(public_view(step($st, true)));
    }
    if ($action === 'ads' && !$running) {
        if (($st['date'] ?? '') !== date('Y-m-d')) $st = ['started' => date('d.m.Y H:i'), 'started_ts' => time(), 'ads_raw' => null, 'ads_error' => null, 'report_id' => null];
        out(public_view(step($st, true)));
    }
    if ($action === 'start' || $action === 'poll' || $action === 'ads') {
        if (!$st) out(['ok' => true, 'status' => 'none']);
        if (($st['status'] ?? '') !== 'running') out(public_view($st));
        out(public_view(step($st, false)));
    }
    fail('Unbekannte Aktion');
} catch (Throwable $e) {
    fail($e->getMessage(), 500);
} finally {
    flock($lock, LOCK_UN);
}
