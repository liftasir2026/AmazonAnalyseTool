<?php
// Datenabgleich für die Cloud-Analyse (Ersatz für FTP, das in der Cloud gesperrt ist).
//   GET  ?list=data                 → {"files": {name: mtime}}
//   GET  ?f=data/<name>.json        → Datei (auch state/<name>.json, cron/nightrule_config.json)
//   PUT  ?f=data/<name>.json        → Datei schreiben (nur data/, nur gültiges JSON)
// Authentifizierung: Header X-Sync-Token; verglichen mit state/sync_token.sha256.
header('Content-Type: application/json; charset=utf-8');
$base = dirname(__DIR__);
$hashFile = $base . '/state/sync_token.sha256';
$tok = $_SERVER['HTTP_X_SYNC_TOKEN'] ?? '';
if (!is_file($hashFile) || $tok === '' || !hash_equals(trim(file_get_contents($hashFile)), hash('sha256', $tok))) {
    http_response_code(403); echo '{"error":"forbidden"}'; exit;
}
function bad($c, $m) { http_response_code($c); echo json_encode(['error' => $m]); exit; }
if (isset($_GET['list'])) {
    if ($_GET['list'] !== 'data') bad(400, 'list');
    $out = [];
    foreach (glob($base . '/data/*.json') as $f) $out[basename($f)] = filemtime($f);
    echo json_encode(['files' => $out]); exit;
}
$f = $_GET['f'] ?? '';
if (!preg_match('#^(data|state)/[A-Za-z0-9._-]+\.json$#', $f) && $f !== 'cron/nightrule_config.json') bad(400, 'path');
$path = $base . '/' . $f;
$m = $_SERVER['REQUEST_METHOD'];
if ($m === 'GET') {
    if (!is_file($path)) bad(404, 'not found');
    readfile($path); exit;
}
if ($m === 'PUT' || $m === 'POST') {
    if (strpos($f, 'data/') !== 0) bad(403, 'read only');
    $body = file_get_contents('php://input');
    if ($body === '' || json_decode($body) === null && trim($body) !== 'null') bad(400, 'invalid json');
    if (strlen($body) > 30 * 1024 * 1024) bad(413, 'too large');
    $tmp = $path . '.tmp' . getmypid();
    if (file_put_contents($tmp, $body, LOCK_EX) === false || !rename($tmp, $path)) bad(500, 'write failed');
    echo json_encode(['ok' => true, 'bytes' => strlen($body)]); exit;
}
bad(405, 'method');
