<?php
/**
 * Plugin Name:       LeagueLedger Pub Quiz
 * Plugin URI:        https://www.leagueledger.net/
 * Description:       Shows a LeagueLedger quiz league table with [leagueledger league="your-league"] or the pub's whole quiz showcase (next dates, news, winners, table) with [leagueledger pub="your-pub"].
 * Version:           1.1.0
 * Requires at least: 5.8
 * Requires PHP:      7.4
 * Author:            LeagueLedger
 * License:           Proprietary
 * Text Domain:       leagueledger
 *
 * Pub showcase:  [leagueledger pub="irish-rover"]
 *   pub      pub slug (from the pub's LeagueLedger page /pubs/<slug>)
 *   hero     yes | no: show the pub's header with logo   (default: yes)
 *   social   yes | no: show the Instagram/Facebook block (default: no)
 *   lang     en | de: language of the showcase           (default: visitor's browser)
 *   The showcase is an iframe that grows to its content height automatically.
 *
 * League table attributes:
 *   league   league slug, e.g. "irish-rover"
 *   view     teams | players | both            (default: both)
 *   season   season id, "current" or "all"     (default: current)
 *   stage    full | halfway                    (default: full)
 *   limit    rows per table                    (default: 20)
 *   mode     table | iframe                    (default: table)
 *   height   iframe height in px, mode=iframe  (default: 900)
 *   server   LeagueLedger base URL             (default: https://app.leagueledger.net)
 *
 * mode="table" renders plain HTML on the server (cached for 5 minutes, good for
 * SEO and themes); mode="iframe" embeds the hosted widget instead.
 */

if (!defined('ABSPATH')) {
    exit;
}

const LEAGUELEDGER_DEFAULT_SERVER = 'https://app.leagueledger.net';
const LEAGUELEDGER_CACHE_SECONDS = 300;

function leagueledger_query_args(array $atts): array
{
    $args = array(
        'season' => sanitize_text_field($atts['season']),
        'stage'  => $atts['stage'] === 'halfway' ? 'halfway' : 'full',
    );
    return array_filter($args, 'strlen');
}

/**
 * Only fetch from LeagueLedger servers the site admin allows.
 *
 * Any post author can write a shortcode, so the server attribute must not turn
 * the WordPress host into a proxy for arbitrary URLs. Allowed: the default
 * server plus hosts added through the 'leagueledger_allowed_hosts' filter.
 * Anything else falls back to the default server.
 */
function leagueledger_allowed_server($value): string
{
    $server = esc_url_raw(untrailingslashit((string) $value), array('https'));
    $host = $server !== '' ? wp_parse_url($server, PHP_URL_HOST) : null;
    $port = $server !== '' ? wp_parse_url($server, PHP_URL_PORT) : null;
    $path = $server !== '' ? (string) wp_parse_url($server, PHP_URL_PATH) : '';
    $allowed = (array) apply_filters('leagueledger_allowed_hosts',
        array(wp_parse_url(LEAGUELEDGER_DEFAULT_SERVER, PHP_URL_HOST)));
    $allowed = array_map('strtolower', $allowed);
    if (!$host || $port || ($path !== '' && $path !== '/') || !in_array(strtolower($host), $allowed, true)) {
        return LEAGUELEDGER_DEFAULT_SERVER;
    }
    return 'https://' . strtolower($host);
}

function leagueledger_fetch(string $server, string $league, array $args)
{
    $url = trailingslashit($server) . 'api/public/leagues/' . rawurlencode($league) . '/standings';
    $url = add_query_arg($args, $url);
    $cache_key = 'leagueledger_' . md5($url);
    $cached = get_transient($cache_key);
    if ($cached !== false) {
        return $cached;
    }
    // wp_safe_remote_get refuses private/loopback addresses and odd ports.
    $response = wp_safe_remote_get($url, array(
        'timeout' => 8,
        'redirection' => 0,
        'headers' => array('Accept' => 'application/json'),
    ));
    if (is_wp_error($response) || wp_remote_retrieve_response_code($response) !== 200) {
        return null;
    }
    $data = json_decode(wp_remote_retrieve_body($response), true);
    if (!is_array($data)) {
        return null;
    }
    set_transient($cache_key, $data, LEAGUELEDGER_CACHE_SECONDS);
    return $data;
}

function leagueledger_render_table(array $rows, string $kind, int $limit): string
{
    if (empty($rows)) {
        return '<p class="leagueledger-empty">' . esc_html__('No results yet.', 'leagueledger') . '</p>';
    }
    $is_players = $kind === 'players';
    $html  = '<table class="leagueledger-table leagueledger-' . esc_attr($kind) . '"><thead><tr>';
    $html .= '<th>#</th><th>' . esc_html($is_players ? __('Player', 'leagueledger') : __('Team', 'leagueledger')) . '</th>';
    $html .= '<th>' . esc_html__('League points', 'leagueledger') . '</th>';
    $html .= '<th>' . esc_html__('Wins', 'leagueledger') . '</th>';
    $html .= '<th>' . esc_html__('Nights', 'leagueledger') . '</th>';
    if ($is_players) {
        $html .= '<th>' . esc_html__('Played for', 'leagueledger') . '</th>';
    }
    $html .= '</tr></thead><tbody>';
    foreach (array_slice($rows, 0, $limit) as $row) {
        $html .= '<tr>';
        $html .= '<td>' . esc_html((string) ($row['rank'] ?? '')) . '</td>';
        $html .= '<td>' . esc_html((string) ($row['name'] ?? '')) . '</td>';
        $html .= '<td><strong>' . esc_html((string) ($row['league_points'] ?? 0)) . '</strong></td>';
        $html .= '<td>' . esc_html((string) ($row['wins'] ?? 0)) . '</td>';
        $html .= '<td>' . esc_html((string) ($row['quiz_nights'] ?? 0)) . '</td>';
        if ($is_players) {
            $teams = isset($row['teams']) && is_array($row['teams']) ? $row['teams'] : array();
            $html .= '<td>' . esc_html(implode(', ', array_map('strval', $teams))) . '</td>';
        }
        $html .= '</tr>';
    }
    return $html . '</tbody></table>';
}

function leagueledger_yes($value): string
{
    return in_array(strtolower(trim((string) $value)), array('yes', '1', 'true', 'on'), true) ? '1' : '0';
}

/**
 * Sizes showcase iframes to the height the embedded page reports via postMessage.
 * Only messages from the iframe's own LeagueLedger origin are accepted.
 */
function leagueledger_resize_script(): void
{
    static $done = false;
    if ($done) {
        return;
    }
    $done = true;
    $js = '(function(){window.addEventListener("message",function(e){'
        . 'var d=e.data;if(!d||d.type!=="leagueledger:height")return;'
        . 'var h=parseInt(d.height,10);if(!(h>0))return;'
        . 'document.querySelectorAll("iframe.leagueledger-showcase").forEach(function(f){'
        . 'if(f.contentWindow===e.source&&f.dataset.origin===e.origin){f.style.height=Math.min(h,20000)+"px";}});});})();';
    wp_register_script('leagueledger-resize', false, array(), '1.1.0', true);
    wp_enqueue_script('leagueledger-resize');
    wp_add_inline_script('leagueledger-resize', $js);
}

function leagueledger_pub_showcase(array $atts): string
{
    $pub = sanitize_title($atts['pub']);
    $server = leagueledger_allowed_server($atts['server']);
    $args = array('hero' => leagueledger_yes($atts['hero']), 'social' => leagueledger_yes($atts['social']));
    if (in_array($atts['lang'], array('en', 'de'), true)) {
        $args['lang'] = $atts['lang'];
    }
    $src = add_query_arg($args, $server . '/embed/pubs/' . rawurlencode($pub));
    leagueledger_resize_script();
    return '<iframe class="leagueledger-showcase" src="' . esc_url($src) . '" data-origin="' . esc_attr($server)
        . '" style="width:100%;border:0;height:1200px" loading="lazy" title="' . esc_attr__('Pub quiz', 'leagueledger')
        . '"></iframe>';
}

function leagueledger_shortcode($atts): string
{
    $atts = shortcode_atts(array(
        'pub'    => '',
        'hero'   => 'yes',
        'social' => 'no',
        'lang'   => '',
        'league' => '',
        'view'   => 'both',
        'season' => 'current',
        'stage'  => 'full',
        'limit'  => '20',
        'mode'   => 'table',
        'height' => '900',
        'server' => LEAGUELEDGER_DEFAULT_SERVER,
    ), $atts, 'leagueledger');

    if (sanitize_title($atts['pub']) !== '') {
        return leagueledger_pub_showcase($atts);
    }
    $league = sanitize_title($atts['league']);
    if ($league === '') {
        return '<p class="leagueledger-error">' . esc_html__('LeagueLedger: please set pub="your-pub-slug" or league="your-league-slug".', 'leagueledger') . '</p>';
    }
    $server = leagueledger_allowed_server($atts['server']);
    $view  = in_array($atts['view'], array('teams', 'players', 'both'), true) ? $atts['view'] : 'both';
    $limit = max(1, min(200, (int) $atts['limit']));
    $args  = leagueledger_query_args($atts);

    if ($atts['mode'] === 'iframe') {
        $src = add_query_arg(array_merge($args, array('view' => $view, 'limit' => $limit)),
            $server . '/embed/leagues/' . rawurlencode($league));
        $height = max(200, min(5000, (int) $atts['height']));
        return '<iframe class="leagueledger-iframe" src="' . esc_url($src) . '" style="width:100%;border:0;height:'
            . esc_attr((string) $height) . 'px" loading="lazy" title="' . esc_attr($league) . '"></iframe>';
    }

    $data = leagueledger_fetch($server, $league, $args);
    if ($data === null) {
        return '<p class="leagueledger-error">' . esc_html__('The league table is not available right now.', 'leagueledger') . '</p>';
    }

    $title = isset($data['season']['name']) ? $data['season']['name'] : ($data['league']['name'] ?? $league);
    if (!empty($data['is_halfway'])) {
        $title .= ' · ' . __('Halfway standings', 'leagueledger');
    }
    $html  = '<div class="leagueledger">';
    $html .= '<p class="leagueledger-period"><strong>' . esc_html($title) . '</strong>';
    if (!empty($data['from']) && !empty($data['to'])) {
        $html .= ' · ' . esc_html(mysql2date(get_option('date_format'), $data['from'])) . ' – '
            . esc_html(mysql2date(get_option('date_format'), $data['to']));
    }
    $html .= '</p>';
    if ($view === 'teams' || $view === 'both') {
        if ($view === 'both') {
            $html .= '<h3>' . esc_html__('Teams', 'leagueledger') . '</h3>';
        }
        $html .= leagueledger_render_table($data['teams'] ?? array(), 'teams', $limit);
    }
    if ($view === 'players' || $view === 'both') {
        if ($view === 'both') {
            $html .= '<h3>' . esc_html__('Players', 'leagueledger') . '</h3>';
        }
        $html .= leagueledger_render_table($data['players'] ?? array(), 'players', $limit);
    }
    $html .= '<p class="leagueledger-credit"><small><a href="' . esc_url($server . '/leaderboard/') . '" target="_blank" rel="noopener">LeagueLedger</a></small></p>';
    return $html . '</div>';
}
add_shortcode('leagueledger', 'leagueledger_shortcode');

function leagueledger_styles(): void
{
    $css = '.leagueledger-table{width:100%;border-collapse:collapse;margin:0 0 1.5em}'
        . '.leagueledger-table th{background:#123c30;color:#fff;text-align:left;padding:6px 8px}'
        . '.leagueledger-table td{padding:6px 8px;border-top:1px solid #c7c8b4}'
        . '.leagueledger-table tbody tr:first-child td{background:rgba(245,192,103,.25);font-weight:600}';
    wp_register_style('leagueledger', false, array(), '1.1.0');
    wp_enqueue_style('leagueledger');
    wp_add_inline_style('leagueledger', $css);
}
add_action('wp_enqueue_scripts', 'leagueledger_styles');
