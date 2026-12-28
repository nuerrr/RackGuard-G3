part of 'main.dart';

bool hasFanFault(Record node, List<Record> incidents) =>
    isRack(node) &&
    (incidents.any(
          (item) =>
              item['active'] == true && ruleOf(item) == '${node['id']}:fan',
        ) ||
        liveNumber(node, 'fan_failed') == 1);

class EquipmentTile extends StatelessWidget {
  const EquipmentTile(
    this.node, {
    super.key,
    required this.incidents,
    this.unit,
    this.onOpen,
    this.compact = false,
  });
  final Record node;
  final List<Record> incidents;
  final String? unit;
  final VoidCallback? onOpen;
  final bool compact;
  @override
  Widget build(BuildContext context) {
    final online = node['state'] == 'Online';
    final fanFault = hasFanFault(node, incidents);
    final unitFault =
        unit != null && online && liveNumber(node, '${unit}_alarm') == 1;
    final state = nonempty(node['state']) ?? 'Awaiting data';
    final inlet = liveNumber(node, 'inlet_c');
    final highlights = !online || compact
        ? <String>[]
        : [
            if (unit != null && liveNumber(node, '${unit}_rpm') != null)
              valueFor('${unit}_rpm', liveNumber(node, '${unit}_rpm'))
            else if (unit != null && liveNumber(node, '${unit}_run') != null)
              valueFor('${unit}_run', liveNumber(node, '${unit}_run')),
            if (isRack(node)) ...[
              if (inlet != null) 'Inlet ${valueFor('inlet_c', inlet)}',
              if (liveNumber(node, 'fan_rpm') case final num rpm)
                valueFor('fan_rpm', rpm)
              else if (liveNumber(node, 'fan_run') case final num run)
                'Fan ${valueFor('fan_run', run).toLowerCase()}',
            ],
            if ((node['id'] == 'room'
                    ? liveNumber(node, 'temperature_c')
                    : null)
                case final num temp)
              valueFor('temperature_c', temp),
          ];
    final labels = [
      StatusLabel(
        state,
        color: online ? accent : warning,
        icon: online ? Icons.wifi_rounded : Icons.sensors_off_rounded,
      ),
      if (fanFault)
        const StatusLabel(
          'Fan fault',
          color: warning,
          icon: Icons.warning_amber_rounded,
        ),
      if (unitFault)
        const StatusLabel(
          'Fault',
          color: danger,
          icon: Icons.report_problem_rounded,
        ),
      if (inlet != null && inlet >= 27)
        const StatusLabel('Too hot now', color: danger, icon: Icons.thermostat),
    ];
    return Panel(
      padding: 14,
      onTap: onOpen,
      children: [
        Row(
          children: [
            Icon(equipmentIcon(node['id']), size: 20, color: muted),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                unit?.toUpperCase() ?? nodeName(node),
                style: subheading,
              ),
            ),
            if (labels.length == 1)
              Expanded(
                child: Align(
                  alignment: Alignment.centerRight,
                  child: labels.first,
                ),
              ),
            if (onOpen != null)
              const Icon(Icons.chevron_right_rounded, color: muted),
          ],
        ),
        if (labels.length > 1) ...[
          vGap,
          Wrap(spacing: 8, runSpacing: 6, children: labels),
        ],
        if (highlights.isNotEmpty) ...[
          vGap,
          Text(highlights.join(' · '), style: smallNote),
        ],
      ],
    );
  }
}

class DoorPanel extends StatelessWidget {
  const DoorPanel(this.node, {super.key, this.onOpen});
  final Record node;
  final VoidCallback? onOpen;
  @override
  Widget build(BuildContext context) {
    final fields = isRack(node)
        ? ['door_front', 'door_rear']
        : ['door_open', 'main_door'];
    final values = {
      for (final field in fields)
        if (liveNumber(node, field) case final num state) field: state,
    };
    final fallback = liveNumber(node, 'door');
    if (values.isEmpty && fallback != null) {
      values['door'] = fallback;
    }
    final open = values.values.contains(1);
    return Panel(
      onTap: onOpen,
      children: [
        Row(
          children: [
            Icon(
              open
                  ? Icons.door_front_door_outlined
                  : Icons.lock_outline_rounded,
              color: open ? warning : muted,
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                isRack(node) ? nodeName(node) : 'Main entrance',
                style: subheading,
              ),
            ),
            if (onOpen != null)
              const Icon(Icons.chevron_right_rounded, color: muted),
          ],
        ),
        if (values.isEmpty) ...[
          vGap,
          Text(
            node['state'] == 'Online'
                ? 'Waiting for a door reading.'
                : nonempty(node['state']) ?? 'Awaiting data',
            style: smallNote,
          ),
        ] else
          for (final entry in values.entries)
            Line(
              titleFor(entry.key),
              valueFor(entry.key, entry.value),
              color: entry.value == 1 ? warning : null,
            ),
      ],
    );
  }
}

List<Widget> nodeDetails(
  Record detail, {
  required String role,
  required String? unit,
  required List<Record> incidents,
  required void Function(Record) openIncident,
  void Function(String)? openCoolingUnit,
  required CoolingController cooling,
}) {
  final node = asMap(detail['node']);
  final readingsNow = readings(node);
  final technician = const {'IT', 'HVAC', 'ELEC'}.contains(role);
  final alerts = incidents
      .where((item) => matchesEquipment(ruleOf(item), node['id'], unit))
      .toList();
  final online = node['state'] == 'Online';
  if (role == 'SECURITY') {
    return [
      Text(updated(stamp(node['at'])), style: smallNote),
      vGap,
      for (final alert in alerts)
        incidentTile(alert, () => openIncident(alert)),
      DoorPanel(node),
    ];
  }
  final predictions = asMap(detail['predictions']);
  final rack = isRack(node);
  final power = node['id'] == 'power';
  final keys = power
      ? <String>[]
      : rack
      ? [
          'fan_failed',
          if (liveNumber(node, 'fan_rpm') != null) 'fan_rpm' else 'fan_run',
          'backup_on',
          if (liveNumber(node, 'backup_rpm') != null)
            'backup_rpm'
          else
            'backup_run',
          'outlet_c',
        ]
      : [
          'temperature_c',
          'temp',
          'humidity_pct',
          'door_open',
          'main_door',
          'door',
          'sensor_ok',
        ];
  final advanced = <String>[
    if (rack) ...[
      'door_front',
      'door_rear',
      'power_w',
      'sensor_fault',
      'fan_auto',
      'sound_abnormal',
      if (technician) 'fan_pwm',
      'fan_w',
      'load_c',
    ],
    if (power) ...[
      for (final ac in ['ac1', 'ac2'])
        if (unit == null || unit == ac) ...['${ac}_alarm', '${ac}_w'],
      if (technician) 'supply_pwm',
      'supply_w',
      'mains_ok',
      'sensor_fault',
    ],
    if (role == 'IT' || role == 'HVAC') ...[
      'stale_cmds',
      'tone_hz',
      'sound_db',
      'bus_v',
      'applied_seq',
    ],
    if (technician) 'rssi_dbm',
    'queue_len',
  ];
  final fields = metrics(readingsNow, keys);
  final extra = metrics(readingsNow, advanced);
  return [
    Wrap(
      spacing: 8,
      runSpacing: 6,
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        StatusLabel(
          nonempty(node['state']) ?? 'Awaiting data',
          color: online ? accent : warning,
          icon: online ? Icons.wifi_rounded : Icons.sensors_off_rounded,
        ),
        if (hasFanFault(node, incidents))
          const StatusLabel(
            'Fan fault',
            color: warning,
            icon: Icons.warning_amber_rounded,
          ),
        Text(updated(stamp(node['at'])), style: smallNote),
      ],
    ),
    const SizedBox(height: 14),
    for (final alert in alerts) incidentTile(alert, () => openIncident(alert)),
    if (power) ...[
      CoolingPanel(controller: cooling, power: node, unit: unit),
      if (openCoolingUnit != null) ...[
        const Section('Cooling units'),
        Card(
          child: Column(
            children: [
              for (final ac in ['ac1', 'ac2'])
                ListTile(
                  key: ValueKey('cooling-unit-$ac'),
                  title: Text('${ac.toUpperCase()} details'),
                  trailing: const Icon(Icons.chevron_right_rounded),
                  onTap: () => openCoolingUnit(ac),
                ),
            ],
          ),
        ),
      ],
    ] else ...[
      if (!online) const Text('Waiting for fresh readings.', style: smallNote),
      if (rack && online) InletGauge(node: node, predictions: predictions),
      if (online && fields.isNotEmpty)
        Panel(padding: 0, children: fields)
      else if (online && !rack)
        const Text('Waiting for sensor readings.', style: smallNote),
    ],
    if (rack) ...[
      MeasuredChart(rows(detail['history'])),
      if (online) ...predictionSummary(predictions),
    ],
    if (online && extra.isNotEmpty) ...[
      vGap,
      Card(
        child: ExpansionTile(
          title: Text(
            role == 'IT' || role == 'HVAC'
                ? 'Advanced'
                : 'Diagnostics and predictions',
          ),
          children: extra,
        ),
      ),
    ],
  ];
}

num? forecastMetric(Record predictions, String key) {
  final entry = asMap(predictions[key]);
  if (predictions.containsKey('fresh') && read(predictions, 'fresh') != 1) {
    return null;
  }
  if (entry['at'] != null && !fresh(entry['at'], seconds: 120)) return null;
  return number(entry['value']);
}

List<Widget> predictionSummary(Record predictions) {
  final ready = forecastMetric(predictions, 'model_ready');
  final health = forecastMetric(predictions, 'fan_health_pct');
  if (ready == null && health == null) return const [];
  return [
    Panel(
      children: [
        const Text('Fan monitoring', style: subheading),
        if (ready != null && ready == 0) ...[
          vGap,
          Text(valueFor('model_ready', ready), style: smallNote),
          if ((
                forecastMetric(predictions, 'learn_minutes'),
                forecastMetric(predictions, 'learn_needed'),
              )
              case (final num minutes, final num needed)) ...[
            vGap,
            Text(
              'Learning: ${digits(minutes)} of ${digits(needed)} minutes',
              style: smallNote,
            ),
          ],
        ],
        if (health != null) ...[
          vGap,
          Text(
            health < 0
                ? valueFor('fan_health_pct', health)
                : '${digits(health)}% of normal fan condition',
          ),
        ],
      ],
    ),
  ];
}

class InletGauge extends StatelessWidget {
  const InletGauge({
    super.key,
    required this.node,
    this.predictions = const {},
    this.highlight = false,
  });
  final Record node, predictions;
  final bool highlight;
  @override
  Widget build(BuildContext context) {
    final inlet = liveNumber(node, 'inlet_c');
    if (inlet == null) return const SizedBox.shrink();
    final eta = forecastMetric(predictions, 'eta_overheat_min');
    final expected = forecastMetric(predictions, 'inlet_expected_c');
    final hot = inlet >= 27;
    final color = hot
        ? danger
        : inlet > 25.5
        ? warning
        : accent;
    return Panel(
      children: [
        Wrap(
          spacing: 10,
          runSpacing: 2,
          alignment: WrapAlignment.spaceBetween,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            Text(
              highlight
                  ? '${nodeName(node)} · Hottest inlet'
                  : 'Inlet temperature',
              style: smallNote,
            ),
            Text(valueFor('inlet_c', inlet), style: subheading),
          ],
        ),
        const SizedBox(height: 12),
        LayoutBuilder(
          builder: (context, box) {
            final width = box.maxWidth;
            final low = math.min(18.0, inlet - 1);
            final high = math.max(30.0, inlet + 1);
            double x(num value) => (width - 14) * (value - low) / (high - low);
            return SizedBox(
              height: 18,
              child: Stack(
                alignment: Alignment.centerLeft,
                children: [
                  Container(
                    height: 6,
                    decoration: BoxDecoration(
                      color: const Color(0xff335069),
                      borderRadius: BorderRadius.circular(10),
                    ),
                  ),
                  Positioned(
                    left: x(27) + 6,
                    child: Container(height: 18, width: 2, color: warning),
                  ),
                  Positioned(
                    left: x(inlet),
                    child: Container(
                      width: 14,
                      height: 14,
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        color: color,
                        border: Border.all(color: canvas, width: 2),
                      ),
                    ),
                  ),
                ],
              ),
            );
          },
        ),
        vGap,
        Wrap(
          spacing: 10,
          runSpacing: 4,
          alignment: WrapAlignment.spaceBetween,
          children: [
            if (hot)
              const Text(
                'Too hot now',
                style: TextStyle(color: danger, fontWeight: FontWeight.w600),
              )
            else if (eta != null)
              Text(
                valueFor('eta_overheat_min', eta),
                style: TextStyle(
                  color: eta < 0 ? muted : warning,
                  fontSize: 13,
                ),
              ),
            if (!hot && expected != null)
              Text(
                'In 5 min: ${valueFor('inlet_c', expected)}',
                style: smallNote,
              ),
            const Text('Limit 27 °C', style: smallNote),
          ],
        ),
      ],
    );
  }
}

typedef Sample = ({DateTime time, double value});
List<Sample> inletSamples(List<Record> history) {
  final values = <DateTime, double>{};
  for (final row in history) {
    if (row['field'] != 'inlet_c') continue;
    final time = stamp(row['at']);
    final value = number(row['value']);
    if (time == null || value == null || value < -10 || value > 80) continue;
    values[time] = value.toDouble();
  }
  return [for (final e in values.entries) (time: e.key, value: e.value)]
    ..sort((a, b) => a.time.compareTo(b.time));
}

class MeasuredChart extends StatelessWidget {
  const MeasuredChart(this.history, {super.key});
  final List<Record> history;
  @override
  Widget build(BuildContext context) {
    final data = inletSamples(history);
    if (data.length < 2) {
      return Panel(
        children: [
          const Text('Measured inlet temperature', style: subheading),
          vGap,
          const Text(
            'Waiting for more temperature readings.',
            style: smallNote,
          ),
        ],
      );
    }
    final peak = data.map((s) => s.value).reduce(math.max);
    final span = data.last.time.difference(data.first.time);
    final start = timeOfDay(data.first.time, seconds: span.inMinutes < 2);
    final end = timeOfDay(data.last.time, seconds: span.inMinutes < 2);
    return Panel(
      children: [
        const Text('Measured inlet temperature', style: subheading),
        const SizedBox(height: 4),
        Text(
          'Peak ${valueFor('inlet_c', peak)} · ${data.length} readings',
          style: smallNote,
        ),
        const SizedBox(height: 16),
        Semantics(
          label:
              'Measured inlet temperature from $start to $end. First ${valueFor('inlet_c', data.first.value)}, latest ${valueFor('inlet_c', data.last.value)}.',
          child: SizedBox(
            height: 126,
            child: CustomPaint(painter: _InletPainter(data)),
          ),
        ),
        Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            Text(start, style: smallNote),
            Text(end, style: smallNote),
          ],
        ),
      ],
    );
  }
}

class _InletPainter extends CustomPainter {
  _InletPainter(this.data);
  final List<Sample> data;
  @override
  void paint(Canvas canvas, Size size) {
    final min = data.map((s) => s.value).reduce(math.min);
    final max = data.map((s) => s.value).reduce(math.max);
    final low = math.min(26.0, min - .5).floorToDouble();
    final high = math.max(28.0, max + .5).ceilToDouble();
    final width = size.width - 48;
    if (width <= 0) return;
    final span = data.last.time.difference(data.first.time).inMicroseconds;
    double x(DateTime t) =>
        4 + width * t.difference(data.first.time).inMicroseconds / span;
    double y(double v) => 10 + (high - v) / (high - low) * (size.height - 22);
    final grid = Paint()..strokeWidth = 1;
    for (final tick in [low, 27.0, high]) {
      final threshold = tick == 27;
      final color = threshold ? warning : muted;
      if (!threshold && (y(tick) - y(27)).abs() < 16) continue;
      grid.color = color.withValues(alpha: threshold ? .72 : .22);
      if (threshold) {
        for (double left = 4; left < width; left += 8) {
          canvas.drawLine(
            Offset(left, y(tick)),
            Offset(left + 4, y(tick)),
            grid,
          );
        }
      } else {
        canvas.drawLine(Offset(4, y(tick)), Offset(width + 4, y(tick)), grid);
      }
      final text = TextPainter(
        text: TextSpan(
          text: '${tick.round()}°',
          style: TextStyle(fontFamily: 'Roboto', color: color, fontSize: 12),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      text.paint(canvas, Offset(width + 13, y(tick) - text.height / 2));
      text.dispose();
    }
    final path = Path();
    final dot = Paint()..color = accent;
    Sample? previous;
    for (final sample in data) {
      final point = Offset(x(sample.time), y(sample.value));
      if (previous == null ||
          sample.time.difference(previous.time).inSeconds > 120) {
        path.moveTo(point.dx, point.dy);
      } else {
        path.lineTo(point.dx, point.dy);
      }
      canvas.drawCircle(point, data.length < 24 ? 2.5 : 1.5, dot);
      previous = sample;
    }
    canvas.drawPath(
      path,
      Paint()
        ..color = accent
        ..style = PaintingStyle.stroke
        ..strokeWidth = 2
        ..strokeJoin = StrokeJoin.round,
    );
    canvas.drawCircle(Offset(x(data.last.time), y(data.last.value)), 4, dot);
  }

  @override
  bool shouldRepaint(_InletPainter oldDelegate) => oldDelegate.data != data;
}
