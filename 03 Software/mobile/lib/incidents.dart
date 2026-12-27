part of 'main.dart';

const backupGuidance = 'Backup fan is running. Check the main fan.';
String ruleOf(Record item) => nonempty(item['rule']) ?? '';
String kindOf(Record item) => ruleOf(item).split(':').last;
String alertEquipment(Record item) {
  final node = ruleOf(item).split(':').first;
  return node.startsWith('rack_')
      ? friendly(node)
      : switch (node) {
          'power' => 'Cooling',
          'room' => 'Room Sensor',
          _ => 'System',
        };
}

String alertSeverity(Record item) => switch (item['severity']) {
  'critical' => 'Critical',
  'warning' => 'Warning',
  _ => 'Info',
};
Color alertColor(Record item) => item['active'] != true
    ? muted
    : switch (item['severity']) {
        'critical' => danger,
        'warning' => warning,
        _ => muted,
      };
IconData alertIcon(Record item) => switch (item['severity']) {
  'critical' => Icons.report_problem_rounded,
  'warning' => Icons.warning_amber_rounded,
  _ => Icons.info_outline_rounded,
};
String incidentTitle(Record item) {
  final name = alertEquipment(item);
  final message = nonempty(item['message']);
  return switch (kindOf(item)) {
    'fan' => '$name fan fault',
    'degraded' => '$name ventilation unavailable',
    'hot' =>
      name == 'Room Sensor'
          ? 'Room temperature is high'
          : '$name is overheating',
    'hotspot' => '$name is getting hot',
    'sound' => 'Unusual fan sound at $name',
    'sensor' => '$name sensor fault',
    'offline' => '$name is offline',
    'clock' => '$name clock needs attention',
    'ac1_failed' => 'AC1 fault',
    'ac2_failed' => 'AC2 fault',
    'ac_off' => 'No AC unit is running',
    'ac_nocool' => 'Cooling unavailable',
    'mains' => 'Mains power lost',
    'power' => '$name near power limit',
    'idle' => '$name has a low workload',
    'door' => '$name door left open',
    'predict_overheat_forecast' => '$name may overheat soon',
    'predict_rapid_rise' => '$name is heating up fast',
    'predict_noise_rising' => '$name fan noise is rising',
    'predict_fan_wear' => '$name fan performance is falling',
    'predict_anomaly' => 'Unusual activity at $name',
    'predict_ac_weak' => 'Cooling performance is falling',
    _ => message == null ? '$name alert' : friendly(message),
  };
}

String? guidance(Record item) {
  if (item['active'] != true) return null;
  return switch (kindOf(item)) {
    'fan' when item['backup_running'] == true => backupGuidance,
    'fan' when item['backup_running'] == false =>
      'Check the main fan and backup fan immediately.',
    'fan' => 'Check the main fan and verify backup airflow.',
    'degraded' => 'Check both fans and restore airflow.',
    'hot' when ruleOf(item).startsWith('room:') => 'Check room ventilation.',
    'hot' || 'hotspot' || 'predict_overheat_forecast' || 'predict_rapid_rise' =>
      'Check the vents and airflow at ${alertEquipment(item)}.',
    'ac1_failed' ||
    'ac2_failed' ||
    'ac_off' ||
    'ac_nocool' ||
    'predict_ac_weak' => 'Ask the HVAC technician to check the AC units.',
    'sensor' => 'Check the sensor and its wiring.',
    'offline' => 'Check the power and network connection.',
    'clock' => 'Check the network time settings.',
    'sound' ||
    'predict_noise_rising' ||
    'predict_fan_wear' => 'Ask the rack technician to inspect the fan.',
    'door' => 'Close the door to restore airflow.',
    'door_open' ||
    'door_front' ||
    'door_rear' => 'Check that the access was authorized.',
    'power' => 'Do not add load until the power draw is checked.',
    'idle' => 'Review the workload with IT.',
    _ => null,
  };
}

bool canAcknowledge(Record item, Record account) =>
    const {
      'NOC',
      'NOC_LEAD',
      'HVAC',
      'ELEC',
      'IT',
      'SECURITY',
    }.contains(account['role']) &&
    item['can_ack'] == true &&
    item['active'] == true &&
    nonempty(item['acked_by']) == null &&
    item['id'] is String &&
    validId(item['id']);

String? acknowledgedBy(Record item) {
  final who = nonempty(item['acked_by']);
  if (who == null) return null;
  if (who.startsWith('mobile:')) return 'Mobile operator';
  return friendly(who);
}

String? escalation(Record item) {
  if (stamp(item['escalated_at']) == null) return null;
  final target = nonempty(item['escalated_to']);
  return switch (target) {
    'NOC_LEAD' || 'NOC shift lead' || 'Shift lead' => 'Sent to the shift lead.',
    'HVAC' => 'Sent to the HVAC technician.',
    'MANAGER' => 'Sent to the manager.',
    null => 'Escalated.',
    _ => 'Sent to $target.',
  };
}

Widget incidentTile(
  Record item,
  VoidCallback open, {
  bool showGuidance = true,
}) {
  final active = item['active'] == true;
  final tone = alertColor(item);
  final info = [
    if (active)
      alertSeverity(item)
    else if (item['resolved_at'] != null)
      'Resolved'
    else
      'Past alert',
    if (active && acknowledgedBy(item) != null) 'Acknowledged',
    if (active && escalation(item) != null) 'Escalated',
  ];
  return Panel(
    onTap: open,
    children: [
      Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(
            active ? alertIcon(item) : Icons.history_rounded,
            color: tone,
            size: 22,
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  incidentTitle(item),
                  style: const TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  info.join(' · '),
                  style: TextStyle(
                    color: tone,
                    fontSize: 13,
                    fontWeight: FontWeight.w500,
                  ),
                ),
                if (showGuidance &&
                    active &&
                    kindOf(item) == 'fan' &&
                    item['backup_running'] == true) ...[
                  const SizedBox(height: 4),
                  const Text(backupGuidance, style: smallNote),
                ],
              ],
            ),
          ),
          const Icon(Icons.chevron_right_rounded, color: muted),
        ],
      ),
    ],
  );
}

Route<void> incidentRoute(Api api, String id, Record account) =>
    MaterialPageRoute<void>(
      builder: (_) => Detail(
        title: 'Incident',
        simulated: isSimulation(account),
        load: () => api.request('/v1/incidents/$id'),
        render: (item, refresh) => incidentBody(item, api, account, refresh),
      ),
    );

List<Widget> incidentBody(
  Record item,
  Api api,
  Record account,
  VoidCallback reload,
) {
  final active = item['active'] == true;
  final tone = alertColor(item);
  final opened = stamp(item['at']);
  final closed = stamp(item['resolved_at']);
  final ack = stamp(item['acknowledged_at']);
  final escalated = stamp(item['escalated_at']);
  final peak = number(item['peak_inlet_c']);
  final verified = number(item['verified_cooling_s']);
  final resolution = nonempty(item['resolution_message']);
  final who = acknowledgedBy(item);
  final manager = account['role'] == 'MANAGER';
  final events = <(DateTime, String)>[
    if (opened != null) (opened, 'Incident opened'),
    if (ack != null) (ack, 'Acknowledged'),
    if (escalated != null) (escalated, escalation(item)!),
    if (closed != null) (closed, 'Resolved'),
  ]..sort((a, b) => a.$1.compareTo(b.$1));
  return [
    Panel(
      tone: tone,
      children: [
        Row(
          children: [
            Icon(
              active ? alertIcon(item) : Icons.history_rounded,
              color: tone,
              size: 20,
            ),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                active
                    ? alertSeverity(item)
                    : closed != null
                    ? 'Resolved'
                    : 'No longer reporting',
                style: TextStyle(color: tone, fontWeight: FontWeight.w600),
              ),
            ),
          ],
        ),
        vGap,
        Text(incidentTitle(item), style: heading),
        if ((manager ? null : guidance(item)) case final String hint) ...[
          vGap,
          Text(hint),
        ],
        if (!manager && active && kindOf(item) == 'fan') ...[
          vGap,
          const Text(
            'Possible cause: loose cable or loss of fan power.',
            style: smallNote,
          ),
        ],
      ],
    ),
    if (canAcknowledge(item, account)) ...[
      AcknowledgeButton(
        key: ValueKey(item['id']),
        api: api,
        id: item['id'],
        reload: reload,
      ),
      vGap,
    ],
    Panel(
      padding: 0,
      children: [
        if (nonempty(item['team']) case final String team)
          Line('Assigned team', team),
        if (who != null)
          Line('Acknowledged by', who)
        else if (active)
          const Line('Response', 'Not acknowledged yet'),
        if (escalation(item) case final String info) Line('Escalation', info),
      ],
    ),
    if (closed != null && opened != null && !closed.isBefore(opened)) ...[
      const Section('Incident result'),
      if (resolution != null)
        Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: Text(friendly(resolution), style: smallNote),
        ),
      Panel(
        padding: 0,
        children: [
          if (ack != null && !ack.isBefore(opened) && !ack.isAfter(closed))
            Line(
              'Time to acknowledge',
              elapsed(ack.difference(opened).inSeconds),
            ),
          Line('Time to resolve', elapsed(closed.difference(opened).inSeconds)),
          if (peak != null) Line('Hottest inlet', valueFor('inlet_c', peak)),
          if (account['mode'] == 'live' && verified != null && verified >= 0)
            Line('Cooling confirmation time', elapsed(verified)),
          if (item.containsKey('escalated_at'))
            Line('Escalated', escalated == null ? 'No' : 'Yes'),
        ],
      ),
    ],
    if (events.isNotEmpty) ...[
      const Section('Timeline'),
      Panel(
        children: [
          for (final (time, label) in events)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 9),
              child: Row(
                children: [
                  Text(
                    timeOfDay(time, seconds: true),
                    style: const TextStyle(
                      color: muted,
                      fontFeatures: [FontFeature.tabularFigures()],
                    ),
                  ),
                  const Padding(
                    padding: EdgeInsets.symmetric(horizontal: 12),
                    child: Icon(Icons.circle, size: 8, color: accent),
                  ),
                  Expanded(child: Text(label)),
                ],
              ),
            ),
        ],
      ),
    ],
  ];
}

class AcknowledgeButton extends StatefulWidget {
  const AcknowledgeButton({
    super.key,
    required this.api,
    required this.id,
    required this.reload,
  });
  final Api api;
  final String id;
  final VoidCallback reload;

  @override
  State<AcknowledgeButton> createState() => _AcknowledgeButtonState();
}

class _AcknowledgeButtonState extends State<AcknowledgeButton> {
  bool pending = false;
  Timer? retry;

  @override
  void dispose() {
    retry?.cancel();
    super.dispose();
  }

  Future<void> send() async {
    if (pending) return;
    setState(() => pending = true);
    try {
      await widget.api.request('/v1/incidents/${widget.id}', body: {});
      if (!mounted) return;
      widget.reload();
      retry = Timer(const Duration(seconds: 15), () {
        setState(() => pending = false);
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text(
              'Acknowledgement still unconfirmed. Refresh to check before retrying.',
            ),
          ),
        );
      });
    } catch (error) {
      if (!mounted) return;
      setState(() => pending = false);
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(describe(error))));
    }
  }

  @override
  Widget build(BuildContext context) => FilledButton.icon(
    icon: Icon(pending ? Icons.hourglass_top_rounded : Icons.done_rounded),
    onPressed: pending ? null : send,
    label: Text(pending ? 'Waiting for confirmation…' : 'Acknowledge incident'),
  );
}
