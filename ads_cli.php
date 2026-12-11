<?php
// Kleines CLI-Werkzeug für die Amazon Ads API (SP v3). Nutzung: php ads.php <methode> <pfad> <media> '<json>'
$cfgFile = __DIR__ . '/../AmazonCampaignTool/all-inkl-cron/config.php';
// Mac: config.php; Cloud: Umgebungsvariablen AMZ_ADS_*
$c = is_file($cfgFile) ? require $cfgFile : ['client_id' => getenv('AMZ_ADS_CLIENT_ID'), 'client_secret' => getenv('AMZ_ADS_CLIENT_SECRET'), 'refresh_token' => getenv('AMZ_ADS_REFRESH_TOKEN'), 'profile_id' => getenv('AMZ_ADS_PROFILE_ID')];
function tok($c){ $ch=curl_init('https://api.amazon.com/auth/o2/token'); curl_setopt_array($ch,[CURLOPT_POST=>1,CURLOPT_RETURNTRANSFER=>1,CURLOPT_POSTFIELDS=>http_build_query(['grant_type'=>'refresh_token','refresh_token'=>$c['refresh_token'],'client_id'=>$c['client_id'],'client_secret'=>$c['client_secret']])]); return json_decode(curl_exec($ch),true)['access_token']; }
$m=['campaign'=>'application/vnd.spCampaign.v3+json','adgroup'=>'application/vnd.spAdGroup.v3+json','keyword'=>'application/vnd.spKeyword.v3+json','target'=>'application/vnd.spTargetingClause.v3+json','productad'=>'application/vnd.spProductAd.v3+json'];
[$x,$method,$path,$media,$body]=$argv; $t=tok($c);
$ch=curl_init('https://advertising-api-eu.amazon.com'.$path);
curl_setopt_array($ch,[CURLOPT_CUSTOMREQUEST=>$method,CURLOPT_RETURNTRANSFER=>1,CURLOPT_POSTFIELDS=>$body,CURLOPT_HTTPHEADER=>['Authorization: Bearer '.$t,'Amazon-Advertising-API-ClientId: '.$c['client_id'],'Amazon-Advertising-API-Scope: '.$c['profile_id'],'Content-Type: '.explode('|',$m[$media]??$media)[0],'Accept: '.(explode('|',$m[$media]??$media)[1]??explode('|',$m[$media]??$media)[0])]]);
$r=curl_exec($ch); echo curl_getinfo($ch,CURLINFO_HTTP_CODE),"\n",$r,"\n";
