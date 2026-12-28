part of 'main.dart';

// One controller per signed-in account. Home and Cooling share the same
// command, including when the user navigates while waiting for RPM feedback.
class CoolingController extends ChangeNotifier {
  CoolingController(this.api, this.account, this.refresh);
  final Api api;
  final Record account;
  final Future<void> Function() refresh;
  Record state = const {};
  Record? latestPower;
  bool increasing = false;
  Timer? _poll;
  bool _disposed = false;
  bool sending = false;
  bool _polling = false;
  int revision = 0;
  String? failure;
  String? get mode => nonempty(state['mode']);
  String? get status => nonempty(state['status']);
  bool get waiting => status == 'waiting';
  bool get simulated => isSimulation(account) || state['simulated'] == true;
  bool get verifiedLive =>
      !simulated &&
      account['mode'] == 'live' &&
      state['simulated'] == false &&
      mode == 'full' &&
      state['requested_mode'] == 'full';

  String? get action {
    if (sending || waiting || failure != null) return null;
    final caps = asMap(account['capabilities']);
    final role = account['role'];
    if (mode == 'full') {
      if (const {'HVAC', 'NOC_LEAD'}.contains(role) &&
          caps['smart_cooling'] == true) {
        return 'smart';
      }
    } else if ((mode == 'smart' || mode == 'low') &&
        const {'HVAC', 'NOC_LEAD', 'NOC'}.contains(role) &&
        caps['full_cooling'] == true) {
      return 'full';
    }
    return null;
  }

  // A slower overview read that began before a POST or a newer poll must
  // never replace the status of that request.
  void overview(Record data, int started, {bool online = true}) {
    if (_disposed || started != revision || sending || _polling) return;
    if (!online) {
      failure = 'Cooling status unavailable. Refresh to check the AC units.';
      notifyListeners();
      return;
    }
    final next = rows(data['nodes'])
        .where((n) => n['id'] == 'power')
        .firstOrNull;
    final before = liveNumber(latestPower ?? const {}, 'commanded_speed_pct');
    final after = liveNumber(next ?? const {}, 'commanded_speed_pct');
    increasing =
        mode == 'smart' && before != null && after != null && after > before;
    latestPower = next;
    _accept(asMap(data['cooling']));
  }

  void _accept(Record data) {
    if (_disposed) return;
    ++revision;
    state = data;
    failure = null;
    _poll?.cancel();
    if (waiting) {
      _poll = Timer(const Duration(seconds: 2), check);
    }
    notifyListeners();
  }

  Future<void> check() async {
    if (_disposed || sending || _polling) return;
    _polling = true;
    final wasWaiting = waiting;
    try {
      final result = await api.request('/v1/cooling');
      if (_disposed) return;
      _accept(result);
      if (wasWaiting && !waiting) unawaited(refresh());
    } catch (_) {
      if (_disposed) return;
      failure = 'Cooling status unavailable. Refresh to check the AC units.';
      notifyListeners();
    } finally {
      _polling = false;
    }
  }

  Future<void> send(String requested) async {
    if (_disposed || action != requested || _polling) return;
    sending = true;
    ++revision;
    notifyListeners();
    try {
      final result = await api.request(
        '/v1/cooling',
        body: {'mode': requested},
      );
      if (_disposed) return;
      sending = false;
      _accept(result);
      unawaited(refresh());
    } catch (error) {
      if (_disposed) return;
      sending = false;
      failure = error is FormatException
          ? error.message
          : 'No reply. Check cooling status before trying again.';
      notifyListeners();
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _poll?.cancel();
    super.dispose();
  }
}

class CoolingPanel extends StatelessWidget {
  const CoolingPanel({
    super.key,
    required this.controller,
    this.power,
    this.unit,
    this.compact = false,
    this.mainAction = true,
    this.onOpen,
  });
  final CoolingController controller;
  final Record? power;
  final String? unit;
  final bool compact;

  /// Full cooling is the large solid button, unless the screen already asks for
  /// an acknowledgement. One screen has one main action.
  final bool mainAction;
  final VoidCallback? onOpen;

  Future<void> confirm(BuildContext context, String action) async {
    if (action == 'full') {
      final yes = await showDialog<bool>(
        context: context,
        builder: (dialog) => AlertDialog(
          backgroundColor: surface,
          title: const Text('Start full cooling?'),
          content: Text(
            controller.simulated
                ? 'This is a simulation. No physical AC units will change speed.'
                : 'Smart cooling already adjusts the fan speed automatically. Use full cooling for a special load. Only HVAC or the shift lead can return it to normal.',
          ),
          actions: [
            FilledButton.icon(
              onPressed: () => Navigator.pop(dialog, true),
              icon: const Icon(Icons.ac_unit),
              label: const Text('Start full cooling'),
            ),
            OutlinedButton.icon(
              onPressed: () => Navigator.pop(dialog, false),
              icon: const Icon(Icons.close),
              label: const Text('Cancel'),
            ),
          ],
        ),
      );
      if (yes != true || !context.mounted) return;
    }
    await controller.send(action);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: controller,
    builder: (context, _) {
      final c = controller;
      final sample = c.latestPower;
      final at = stamp(power?['at']);
      final powerNow =
          sample != null &&
              (at == null || stamp(sample['at'])?.isAfter(at) == true)
          ? sample
          : power;
      final demand = liveNumber(powerNow ?? const {}, 'commanded_speed_pct');
      final full = c.state['requested_mode'] != 'smart';
      final failed = c.status == 'unconfirmed' || c.failure != null;
      final action = c.action;
      final duration = number(c.state['elapsed_s']);
      final (title, description) = switch (c.status) {
        _ when c.failure != null => ('Check cooling status', c.failure!),
        _ when c.sending => (
          'Sending request',
          'Waiting for the cooling controller.',
        ),
        'waiting' => (
          'Waiting for confirmation',
          full
              ? 'Checking AC fan speed…'
              : 'Waiting for smart cooling to resume…',
        ),
        'unconfirmed' => (
          full
              ? 'Full cooling not confirmed. Check the AC units.'
              : 'Smart cooling not confirmed. Check the AC units.',
          'Ask the HVAC technician to check both units.',
        ),
        'confirmed' when c.simulated => (
          'Simulated fan response',
          'The simulated AC fan speed increased.',
        ),
        'confirmed' when c.verifiedLive => (
          'Full cooling confirmed',
          'AC fan speed increased${duration != null && duration >= 0 ? ' in ${elapsed(duration)}' : ''}.',
        ),
        'already_full' => (
          'Already at full cooling',
          'No speed increase was required.',
        ),
        'restored' => (
          'Smart cooling restored',
          'Fan speed adjusts automatically.',
        ),
        _ when c.mode == 'smart' => (
          'Smart cooling',
          c.increasing
              ? 'The system requested a higher fan speed automatically.'
              : demand == 100
              ? 'The system requested full fan speed automatically.'
              : 'Fan speed adjusts automatically.',
        ),
        _ when c.mode == 'full' => (
          'Full cooling mode',
          'Check AC fan speed below.',
        ),
        _ when c.mode == 'low' => (
          'Low cooling mode',
          'Fan speed is set to low.',
        ),
        _ => ('Cooling', 'Waiting for the current mode.'),
      };
      final tone = failed ? warning : accent;
      final visible = power != null || c.state.isNotEmpty || c.failure != null;
      if (!visible) return const SizedBox.shrink();
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Panel(
            tone: failed ? warning : null,
            onTap: onOpen,
            children: [
              if (c.simulated)
                const Align(
                  alignment: Alignment.centerLeft,
                  child: Padding(
                    padding: EdgeInsets.only(bottom: 8),
                    child: Text(
                      'Simulated',
                      style: TextStyle(
                        color: accent,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ),
                ),
              Row(
                children: [
                  Icon(
                    failed
                        ? Icons.warning_amber_rounded
                        : c.waiting || c.sending
                        ? Icons.hourglass_top_rounded
                        : Icons.ac_unit_rounded,
                    color: tone,
                    size: 22,
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Semantics(
                      liveRegion: true,
                      child: Text(title, style: subheading),
                    ),
                  ),
                  if (onOpen != null)
                    const Icon(Icons.chevron_right_rounded, color: muted),
                ],
              ),
              const SizedBox(height: 5),
              Text(description, style: smallNote),
              if (powerNow != null &&
                  (!compact ||
                      c.sending ||
                      c.waiting ||
                      c.status != 'idle' ||
                      c.mode == 'full')) ...[
                const Divider(height: 24),
                if (powerNow['state'] != 'Online')
                  Text(
                    '${powerNow['state'] ?? 'Unavailable'} · Fan speeds unavailable',
                    style: const TextStyle(color: warning),
                  )
                else
                  ...coolingReadings(
                    powerNow,
                    unit: unit,
                    temperatures: !compact,
                  ),
              ],
            ],
          ),
          if (c.failure != null)
            OutlinedButton.icon(
              onPressed: c.check,
              icon: const Icon(Icons.refresh),
              label: const Text('Check status'),
            )
          else if (action == 'full' && mainAction)
            FilledButton.icon(
              onPressed: () => confirm(context, 'full'),
              style: FilledButton.styleFrom(
                minimumSize: const Size.fromHeight(64),
              ),
              icon: const Icon(Icons.ac_unit_rounded, size: 26),
              label: const Text('Full cooling'),
            )
          else if (action != null)
            OutlinedButton.icon(
              onPressed: () => confirm(context, action),
              icon: Icon(
                action == 'full'
                    ? Icons.ac_unit_rounded
                    : Icons.auto_mode_rounded,
              ),
              label: Text(
                action == 'full' ? 'Full cooling' : 'Return to normal',
              ),
            ),
        ],
      );
    },
  );
}

List<Widget> coolingReadings(
  Record power, {
  String? unit,
  bool temperatures = true,
}) {
  final fields = readings(power);
  num? current(String key) {
    final entry = asMap(fields[key]);
    // Older gateways may omit individual timestamps. In that case only
    // present the reported value, never infer command success from it.
    if (entry['at'] != null && !fresh(entry['at'])) return null;
    return number(entry['value']);
  }

  Widget readingRow(
    String name,
    String value, {
    String? state,
    bool alarm = false,
  }) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 6),
    child: Row(
      children: [
        Expanded(
          child: Text(name, style: const TextStyle(color: muted)),
        ),
        if (state != null) ...[
          Flexible(
            child: Text(
              state,
              style: TextStyle(color: alarm ? warning : muted, fontSize: 13),
            ),
          ),
          const SizedBox(width: 10),
        ],
        Expanded(
          flex: 2,
          child: Text(
            value,
            textAlign: TextAlign.end,
            style: const TextStyle(
              fontFeatures: [FontFeature.tabularFigures()],
              fontWeight: FontWeight.w600,
              fontSize: 16,
            ),
          ),
        ),
      ],
    ),
  );
  Widget fan(String id) {
    final rpm = current('${id}_rpm');
    final run = current('${id}_run');
    final on = current('${id}_on');
    final fault = current('${id}_alarm') == 1;
    final status = fault
        ? 'Fault'
        : run == 1 || (rpm != null && rpm > 0)
        ? 'Running'
        : on == 1 && run == 0
        ? 'Not running'
        : on == 0
        ? 'Standby'
        : on == 1
        ? 'On'
        : null;
    return readingRow(
      id.toUpperCase(),
      rpm != null
          ? valueFor('${id}_rpm', rpm)
          : valueFor('${id}_w', current('${id}_w')),
      state: status,
      alarm: fault || (on == 1 && run == 0),
    );
  }

  return [
    for (final id in ['ac1', 'ac2'])
      if (unit == null || unit == id) fan(id),
    if (temperatures)
      for (final field in ['supply_c', 'return_c'])
        readingRow(titleFor(field), valueFor(field, current(field))),
  ];
}
