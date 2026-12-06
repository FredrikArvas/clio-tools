<?php
/**
 * provision_users.php — lägg till eller uppdatera användare i users.csv.
 *
 * Körs på servern som www-data:
 *   sudo -u www-data php scripts/provision_users.php users_input.csv
 *
 * Inputfil (CSV, semikolon, UTF-8, ingen BOM):
 *   email;password;display;active;admin;groups
 *   karl.ullman@gmail.com;HemligtLösenord;Karl Ullman;1;0;Amiraler
 *
 * - active: 1=aktiv, 0=inaktiverad
 * - admin:  1=admin, 0=vanlig användare
 * - groups: pipe-separerade (Amiraler|Alla)
 * - Rader som börjar med # ignoreras.
 * - Befintliga användare UPPDATERAS (hash, display, active, admin, groups).
 * - Inputfilen ska INTE checkas in i git (håller klartext-lösenord).
 *
 * Rättigheter: users.csv är 640 (www-data:www-data). Kör alltid som www-data.
 */

if (php_sapi_name() !== 'cli') {
    echo "Körs bara från kommandoraden.\n";
    exit(1);
}

$webroot = '/var/www/clio_music';
$users_path = $webroot . '/data/users.csv';

if ($argc < 2) {
    echo "Användning: sudo -u www-data php scripts/provision_users.php <inputfil.csv>\n";
    exit(1);
}

$input_path = $argv[1];
if (!file_exists($input_path)) {
    echo "Fel: inputfilen '$input_path' hittades inte.\n";
    exit(1);
}

// Läs inputfil
$new_users = [];
foreach (file($input_path, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES) as $line) {
    if (str_starts_with(trim($line), '#')) continue;
    $parts = str_getcsv($line, ';');
    if (count($parts) < 6) {
        echo "Varning: hoppar över rad med för få kolumner: $line\n";
        continue;
    }
    [$email, $password, $display, $active, $admin, $groups] = $parts;
    $key = strtolower(trim($email));
    $new_users[$key] = [
        'email'    => trim($email),
        'password' => trim($password),
        'display'  => trim($display),
        'active'   => (int)trim($active),
        'admin'    => (int)trim($admin),
        'groups'   => trim($groups),
    ];
}

if (empty($new_users)) {
    echo "Inga användare att provisionera.\n";
    exit(0);
}

// Lås och läs befintlig users.csv
$lock = fopen($users_path . '.lock', 'c');
if (!$lock || !flock($lock, LOCK_EX)) {
    echo "Fel: kunde inte ta lås på users.csv\n";
    exit(1);
}

$existing_lines = file_exists($users_path)
    ? file($users_path, FILE_IGNORE_NEW_LINES)
    : [];

// Bygg ny fil: uppdatera befintliga rader, samla nya
$processed = [];
$output_lines = [];
foreach ($existing_lines as $line) {
    if (str_starts_with(trim($line), '#') || trim($line) === '') {
        $output_lines[] = $line;
        continue;
    }
    $parts = str_getcsv($line, ';');
    if (count($parts) < 4) {
        $output_lines[] = $line;
        continue;
    }
    $key = strtolower(trim($parts[0]));
    if (isset($new_users[$key])) {
        $u = $new_users[$key];
        $hash = password_hash($u['password'], PASSWORD_BCRYPT, ['cost' => 12]);
        $output_lines[] = implode(';', [
            $u['email'], $hash, $u['display'],
            $u['active'], $u['admin'], $u['groups'],
        ]);
        echo "Uppdaterade: {$u['email']}\n";
        $processed[$key] = true;
    } else {
        $output_lines[] = $line;
    }
}

// Lägg till nya användare som inte fanns sedan tidigare
foreach ($new_users as $key => $u) {
    if (isset($processed[$key])) continue;
    $hash = password_hash($u['password'], PASSWORD_BCRYPT, ['cost' => 12]);
    $output_lines[] = implode(';', [
        $u['email'], $hash, $u['display'],
        $u['active'], $u['admin'], $u['groups'],
    ]);
    echo "Lade till: {$u['email']}\n";
}

// Skriv atomiskt
$tmp = $users_path . '.tmp';
file_put_contents($tmp, implode("\n", $output_lines) . "\n");
rename($tmp, $users_path);

flock($lock, LOCK_UN);
fclose($lock);

echo "Klart. " . count($new_users) . " användare provisionerade.\n";
