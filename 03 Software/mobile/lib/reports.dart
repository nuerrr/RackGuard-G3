part of 'main.dart';

bool safeWebUri(Uri url) =>
    (url.scheme == 'https' || url.scheme == 'http') &&
    url.host.isNotEmpty &&
    url.userInfo.isEmpty &&
    !url.authority.contains('@') &&
    url.port > 0 &&
    url.port <= 65535 &&
    !url.pathSegments.any(
      (s) => s == '..' || s == '.' || s.contains('/') || s.contains('\\'),
    );

Uri? grafanaUrl(Record account, Api api, {bool paired = simulator}) {
  final source = nonempty(account['grafana']);
  final backend = Uri.tryParse(api.server);
  if (source == null || backend == null || source.contains('\\')) return null;
  final url = Uri.tryParse(source);
  if (url == null || !safeWebUri(url)) return null;
  if (url.scheme == 'https') return url;
  if (!paired || backend.scheme != 'http') return null;
  if (account['mode'] == 'live' &&
      api.server == usbLive &&
      url.host == '127.0.0.1' &&
      url.port == 18765 &&
      url.path.startsWith('/d/')) {
    return url;
  }
  if (account['mode'] == 'simulation' &&
      simulationOrigin(backend) &&
      url.origin == backend.origin &&
      url.path.startsWith('/grafana/d/')) {
    return url;
  }
  return null;
}

bool dashboardNavigation(Uri initial, String destination) {
  if (destination.contains('\\')) return false;
  final next = Uri.tryParse(destination);
  if (next == null || !safeWebUri(next) || next.origin != initial.origin) {
    return false;
  }
  // The local simulator also hosts an API on this origin.
  return initial.scheme != 'http' ||
      !initial.path.startsWith('/grafana/') ||
      next.path.startsWith('/grafana/');
}

// Only the paired laptop may issue a short-lived dashboard handoff.
// Never put the RackGuard bearer or a Grafana password into the WebView.
bool pairedDashboard(Record account, Api api, {bool paired = simulator}) =>
    paired &&
    account['dashboard_handoff'] == true &&
    grafanaUrl(account, api, paired: paired)?.scheme == 'http';

Future<String> dashboardForm(Api api) async {
  final grant = await api.request('/v1/dashboard-ticket', body: {});
  final ticket = grant['ticket'];
  if (ticket is! String || !RegExp(r'^[a-f0-9]{64}$').hasMatch(ticket)) {
    throw const FormatException('Invalid dashboard session.');
  }
  return 'ticket=$ticket';
}

class Dashboard extends StatefulWidget {
  const Dashboard(
    this.url, {
    super.key,
    this.simulated = false,
    this.pairedApi,
  });
  final Api? pairedApi;
  final Uri url;
  final bool simulated;

  // Keep the Viewer login while the current RackGuard user visits Reports.
  // App startup and sign-out end that session across all embedded dashboards.
  static Future<void> _cleanup = Future.value();
  static WebViewController? _sessionController;
  static Future<void> clearSession() {
    final controller = _sessionController;
    _sessionController = null;
    _cleanup = _cleanup.then((_) async {
      try {
        await controller?.clearLocalStorage();
      } catch (_) {}
      try {
        await controller?.clearCache();
      } catch (_) {}
      if (Platform.isAndroid || Platform.isIOS) {
        try {
          await WebViewCookieManager().clearCookies();
        } catch (_) {}
      }
    });
    return _cleanup;
  }

  @override
  State<Dashboard> createState() => _DashboardState();
}

class _DashboardState extends State<Dashboard> {
  WebViewController? controller;
  bool failed = false;
  bool loading = true;
  bool manual = false;

  @override
  void initState() {
    super.initState();
    unawaited(open());
  }

  Future<void> open({bool fallback = false}) async {
    if (!mounted) return;
    setState(() {
      failed = false;
      loading = true;
      manual = fallback;
    });
    try {
      await Dashboard._cleanup;
      if (!mounted) return;
      final web = controller ??= WebViewController();
      Dashboard._sessionController = web;
      final api = widget.pairedApi;
      final handoff = fallback ? null : api?.endpoint('/grafana/session');
      await web.setJavaScriptMode(JavaScriptMode.unrestricted);
      await web.setNavigationDelegate(
        NavigationDelegate(
          onNavigationRequest: (request) =>
              request.url == handoff?.toString() ||
                  dashboardNavigation(widget.url, request.url)
              ? NavigationDecision.navigate
              : NavigationDecision.prevent,
          onPageFinished: (url) {
            if (mounted) {
              setState(() {
                loading = false;
                manual = Uri.tryParse(url)?.path.endsWith('/login') == true;
              });
            }
          },
          onWebResourceError: (error) {
            if (mounted && error.isForMainFrame == true) {
              setState(() {
                failed = true;
                loading = false;
              });
            }
          },
        ),
      );
      if (!mounted) return;
      setState(() {});
      if (handoff == null || api == null) {
        await web.loadRequest(widget.url);
      } else {
        final body = utf8.encode(await dashboardForm(api));
        if (!mounted || Dashboard._sessionController != web) return;
        await web.loadRequest(
          handoff,
          method: LoadRequestMethod.post,
          body: body,
        );
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          failed = true;
          loading = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(widget.simulated ? 'Grafana · Simulation' : 'Grafana'),
      actions: [
        IconButton(
          tooltip: 'Reload dashboard',
          icon: const Icon(Icons.refresh),
          onPressed: loading ? null : () => open(),
        ),
      ],
    ),
    body: SafeArea(
      child: Column(
        children: [
          if (simulator && (manual || widget.pairedApi == null))
            const Padding(
              padding: EdgeInsets.fromLTRB(16, 0, 16, 10),
              child: Text(
                'If prompted, use the Grafana Viewer login shown on your laptop.',
                style: smallNote,
              ),
            ),
          if (loading) const LinearProgressIndicator(),
          if (failed)
            Padding(
              padding: const EdgeInsets.all(20),
              child: Column(
                children: [
                  const Text(
                    'Could not open the dashboard. Check the Grafana connection.',
                  ),
                  vGap,
                  OutlinedButton.icon(
                    onPressed: () => open(),
                    icon: const Icon(Icons.refresh),
                    label: const Text('Retry'),
                  ),
                  if (widget.pairedApi != null)
                    TextButton(
                      onPressed: () => open(fallback: true),
                      child: const Text('Use Viewer login'),
                    ),
                ],
              ),
            )
          else if (controller != null)
            Expanded(child: WebViewWidget(controller: controller!)),
        ],
      ),
    ),
  );
}

class GrafanaLink extends StatelessWidget {
  const GrafanaLink(this.account, this.api, {super.key});
  final Record account;
  final Api api;
  @override
  Widget build(BuildContext context) {
    final url = grafanaUrl(account, api);
    final simulated = isSimulation(account);
    final paired = pairedDashboard(account, api);
    final description = url == null
        ? 'No dashboard link is available for this account.'
        : paired
        ? 'Opens your dashboard with your RackGuard sign-in.'
        : simulator
        ? 'Use the Grafana Viewer login shown on your laptop.'
        : 'Use your Grafana account to open the dashboard.';
    return Card(
      child: ListTile(
        minTileHeight: 58,
        leading: Icon(
          Icons.dashboard_customize_outlined,
          color: url == null ? muted : accent,
        ),
        title: Text(
          url == null ? 'Grafana' : 'Open Grafana',
          style: const TextStyle(fontWeight: FontWeight.w600),
        ),
        subtitle: Text(description, style: smallNote),
        trailing: url == null
            ? null
            : const Icon(Icons.chevron_right_rounded, color: muted),
        onTap: url == null
            ? null
            : () => Navigator.push(
                context,
                MaterialPageRoute(
                  builder: (_) => Dashboard(
                    url,
                    simulated: simulated,
                    pairedApi: paired ? api : null,
                  ),
                ),
              ),
      ),
    );
  }
}

const notMeasured = 'Not measured yet';
num? currentPower(Record fields, String key) {
  final field = asMap(fields[key]);
  if (field['at'] != null && !fresh(field['at'], seconds: 60)) return null;
  return number(field['value']);
}

String totalPower(Record power) {
  final total = currentPower(power, 'total_w');
  final it = currentPower(power, 'it_w');
  final cooling = currentPower(power, 'cooling_w');
  final result = total ?? (it != null && cooling != null ? it + cooling : null);
  return result == null ? notMeasured : valueFor('total_w', result);
}

String totalEnergy(Record today) {
  final it = number(read(today, 'it_wh'));
  final cool = number(read(today, 'cooling_wh'));
  final observed = number(read(today, 'observed_seconds'));
  if (it == null || cool == null || (observed != null && observed <= 0)) {
    return notMeasured;
  }
  final total = it + cool;
  return total >= 1000
      ? '${digits(total / 1000, 2)} kWh'
      : valueFor('total_wh', total);
}

String comparison(Record today, bool measured) {
  final saved = number(read(today, 'saved_pct'));
  if (!measured ||
      saved == null ||
      (number(read(today, 'comparison_seconds')) ?? 1) <= 0 ||
      (number(read(today, 'baseline_wh')) ?? 1) <= 0) {
    return notMeasured;
  }
  return saved == 0
      ? 'No difference'
      : '${digits(saved.abs())}% ${saved > 0 ? 'less' : 'more'}';
}

List<Widget> energyBody(
  Record data, {
  required bool simulated,
  required bool manager,
}) {
  final today = asMap(data['today']);
  final power = asMap(data['power']);
  final at = latestField({...power, ...today});
  final ratio = currentPower(power, 'ratio');
  final cost = number(read(today, 'cost_egp'));
  final diff = comparison(today, !simulated && data['is_measured'] == true);
  return [
    Text(updated(at), style: smallNote),
    const SizedBox(height: 12),
    Panel(
      children: [
        const Text('Power now', style: smallNote),
        vGap,
        Text(totalPower(power), style: heading),
        if (currentPower(power, 'it_w') != null ||
            currentPower(power, 'cooling_w') != null) ...[
          const Divider(height: 24),
          for (final key in ['it_w', 'cooling_w'])
            if (currentPower(power, key) case final num n)
              Line(titleFor(key), valueFor(key, n)),
        ],
      ],
    ),
    Panel(
      children: [
        const Text('Energy today', style: smallNote),
        vGap,
        Text(totalEnergy(today), style: heading),
        if (ratio != null && ratio > 0) ...[
          const Divider(height: 24),
          Line(titleFor('ratio'), valueFor('ratio', ratio)),
          const Text(
            'PUE estimate for measured prototype loads only.',
            style: smallNote,
          ),
        ],
        if (manager && cost != null && !simulated) ...[
          vGap,
          Text(
            'Estimated cost · ${valueFor('cost_egp', cost)}',
            style: smallNote,
          ),
        ],
      ],
    ),
    Panel(
      children: [
        const Text('Cooling compared with fixed high speed', style: smallNote),
        vGap,
        Text(diff, style: subheading),
        if (diff != notMeasured) ...[
          vGap,
          const Text(
            'Based on matched intervals with smart cooling active.',
            style: smallNote,
          ),
        ],
      ],
    ),
  ];
}
