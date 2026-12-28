part of 'main.dart';

Record asMap(dynamic value) => value is Record ? value : const {};
List<Record> rows(dynamic value) =>
    value is List ? value.whereType<Record>().toList() : const [];
String? nonempty(dynamic value) =>
    value is String && value.trim().isNotEmpty ? value.trim() : null;
num? number(dynamic value) => value is num && value.isFinite ? value : null;
dynamic read(Record fields, String key) => asMap(fields[key])['value'];
Record readings(Record node) => asMap(node['readings']);

bool validId(String id) =>
    id.isNotEmpty &&
    id.length < 512 &&
    !RegExp(r'[/\\?#\s]').hasMatch(id) &&
    id != '.' &&
    id != '..';

bool isSimulation(Record account) =>
    account['mode'] == 'simulation' || account['mode'] == 'room-test';

String roleLabel(String role) => switch (role) {
  'NOC' => 'Operator',
  'NOC_LEAD' => 'Shift lead',
  'IT' => 'Rack technician',
  'HVAC' => 'HVAC technician',
  'ELEC' => 'Electrical technician',
  'MANAGER' => 'Manager',
  'SECURITY' => 'Security',
  _ => 'Viewer',
};

bool isRack(Record node) =>
    node['id'] is String && (node['id'] as String).startsWith('rack_');
String friendly(String value) => value.replaceAllMapped(
  RegExp(r'\brack_0*(\d+)\b', caseSensitive: false),
  (m) => 'Rack ${m[1]}',
);
String nodeName(Record node) => switch (node['id']) {
  'power' => 'Cooling',
  'room' => 'Room Sensor',
  String id when isRack(node) => friendly(id),
  _ => friendly(nonempty(node['name']) ?? 'Equipment'),
};

DateTime? stamp(dynamic value) =>
    value is String ? DateTime.tryParse(value)?.toLocal() : null;
String timeOfDay(DateTime time, {bool seconds = false}) {
  String two(int n) => n.toString().padLeft(2, '0');
  return '${two(time.hour)}:${two(time.minute)}${seconds ? ':${two(time.second)}' : ''}';
}

String clock(DateTime date) =>
    '${date.day} ${const ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][date.month - 1]} · ${timeOfDay(date, seconds: true)}';
String updated(DateTime? time) {
  if (time == null) return 'Waiting for readings';
  final age = DateTime.now().difference(time);
  if (age.inSeconds < -5 || age.inHours >= 1) return 'Updated ${clock(time)}';
  if (age.inSeconds < 2) return 'Updated just now';
  if (age.inMinutes < 1) return 'Updated ${age.inSeconds} seconds ago';
  return 'Updated ${age.inMinutes} ${age.inMinutes == 1 ? 'minute' : 'minutes'} ago';
}

String elapsed(num seconds) {
  final d = Duration(seconds: seconds.round());
  if (d.inHours >= 1) return '${d.inHours} h ${d.inMinutes % 60} min';
  if (d.inMinutes >= 1) return '${d.inMinutes} min ${d.inSeconds % 60} s';
  return '${d.inSeconds} s';
}

DateTime? latest(Iterable<dynamic> timestamps) {
  DateTime? result;
  for (final raw in timestamps) {
    final at = stamp(raw);
    if (at != null && (result == null || at.isAfter(result))) result = at;
  }
  return result;
}

DateTime? latestField(Record map) =>
    latest(map.values.map((e) => asMap(e)['at']));

bool fresh(dynamic at, {int seconds = 30}) {
  final time = stamp(at);
  if (time == null) return false;
  final age = DateTime.now().difference(time);
  return age.inSeconds >= -5 && age < Duration(seconds: seconds);
}

// The backend marks the node online using its newest sample. Older fields
// can still be present in that node. Never use one to claim a fan is running.
num? liveNumber(Record node, String key) {
  final entry = asMap(readings(node)[key]);
  return node['state'] == 'Online' &&
          fresh(entry['at'], seconds: node['id'] == 'room' ? 85 : 30)
      ? number(entry['value'])
      : null;
}

String titleFor(String field) =>
    const {
      'inlet_c': 'Inlet temperature',
      'outlet_c': 'Exhaust temperature',
      'temperature_c': 'Temperature',
      'temp': 'Temperature',
      'temperature_max_c': 'Peak temperature',
      'ac1_on': 'AC1',
      'ac2_on': 'AC2',
      'ac1_alarm': 'AC1 alarm',
      'ac2_alarm': 'AC2 alarm',
      'ac1_rpm': 'AC1 fan speed',
      'ac2_rpm': 'AC2 fan speed',
      'ac1_w': 'AC1 power',
      'ac2_w': 'AC2 power',
      'supply_w': 'Cooling power',
      'power_w': 'Power',
      'total_w': 'Total power',
      'cooling_w': 'Cooling power',
      'it_w': 'IT power',
      'ratio': 'Energy ratio (total ÷ IT)',
      'main_door': 'Main door',
      'door_front': 'Front door',
      'door_rear': 'Rear door',
      'queue_len': 'Queued readings',
      'mains_ok': 'Mains power',
      'sensor_fault': 'Sensor',
      'sensor_ok': 'Sensor health',
      'humidity_pct': 'Relative humidity',
      'hum': 'Relative humidity',
      'fan_rpm': 'Main fan speed',
      'fan_run': 'Main fan motion',
      'backup_run': 'Backup fan motion',
      'fan_ma': 'Fan current',
      'backup_rpm': 'Backup fan speed',
      'backup_on': 'Backup fan',
      'fan_failed': 'Main fan',
      'backup_failed': 'Backup fan condition',
      'sound_abnormal': 'Fan sound',
      'door_open': 'Door',
      'supply_c': 'Supply air',
      'return_c': 'Return air',
      'supply_pwm': 'Cooling demand',
      'supply_rpm': 'Supply fan',
      'cost_egp': 'Estimated cost',
      'saved_pct': 'Cooling savings',
      'eta_overheat_min': 'Overheating risk',
      'fan_health_pct': 'Fan health',
      'model_ready': 'Fan monitoring',
      'stale_cmds': 'Expired commands',
      'state': 'Rack state',
      'tone_hz': 'Fan tone',
      'sound_db': 'Fan sound level',
      'rssi_dbm': 'Wi-Fi signal',
      'fan_pwm': 'Fan demand',
      'bus_v': 'Bus voltage',
      'fan_w': 'Fan power',
      'load_c': 'Server temperature',
      'fan_auto': 'Fan control',
      'applied_seq': 'Last command number',
    }[field] ??
    field
        .replaceAll('_', ' ')
        .replaceFirstMapped(RegExp(r'^.'), (m) => m[0]!.toUpperCase());

String digits(num value, [int decimals = 1]) =>
    value.toStringAsFixed(value % 1 == 0 ? 0 : decimals);
String valueFor(String name, dynamic value) {
  if (value is bool) value = value ? 1 : 0;
  final n = number(value);
  if (n == null) return 'No data';
  if (name == 'eta_overheat_min') {
    if (n == -1) return 'No overheating predicted';
    if (n < 0) return 'Not enough data yet';
    return 'May reach 27 °C in ${digits(n)} ${n == 1 ? 'minute' : 'minutes'}';
  }
  if (name == 'model_ready') {
    return n == 1 ? 'AI monitoring is ready' : 'AI is still learning';
  }
  if (name == 'fan_health_pct' && n < 0) return 'Not enough data yet';
  if (name.contains('door')) return n == 1 ? 'Open' : 'Closed';
  if (name == 'sensor_ok') return n == 1 ? 'Healthy' : 'Fault';
  if (name == 'mains_ok') return n == 1 ? 'Available' : 'Lost';
  if (name == 'fan_auto') return n == 1 ? 'Automatic' : 'Manual';
  if (name.endsWith('_on')) return n == 1 ? 'On' : 'Off';
  if (name.endsWith('_run')) return n == 1 ? 'Running' : 'Not running';
  if (name.endsWith('_alarm') ||
      name.endsWith('_failed') ||
      name == 'sensor_fault' ||
      name == 'sound_abnormal') {
    return n == 1 ? 'Fault' : 'Normal';
  }
  if (name == 'ratio') return n.toStringAsFixed(2);
  final unit = switch (name) {
    'temp' => ' °C',
    'hum' => '%',
    _ when name.endsWith('_c') => ' °C',
    _ when name.endsWith('_rpm') => ' RPM',
    _ when name.endsWith('_w') => ' W',
    _ when name.endsWith('_ma') => ' mA',
    _ when name.endsWith('_wh') => ' Wh',
    _ when name.endsWith('_egp') => ' EGP',
    _ when name.endsWith('_pct') || name.endsWith('_pwm') => '%',
    _ when name.endsWith('_hz') => ' Hz',
    _ when name.endsWith('_db') => ' dB',
    _ when name.endsWith('_dbm') => ' dBm',
    _ when name.endsWith('_v') => ' V',
    _ => '',
  };
  return '${digits(n, name.endsWith('_egp') ? 4 : 1)}$unit';
}

List<Widget> metrics(Record values, Iterable<String> keys) => [
  for (final key in keys)
    if (number(read(values, key)) != null)
      Line(titleFor(key), valueFor(key, read(values, key))),
];

IconData equipmentIcon(String id) => switch (id) {
  'power' => Icons.ac_unit_rounded,
  'room' => Icons.sensors_rounded,
  _ => Icons.dns_outlined,
};
bool matchesEquipment(String rule, String node, String? unit) {
  if (!rule.startsWith('$node:')) return false;
  if (unit == null) return true;
  final other = unit == 'ac1' ? 'ac2' : 'ac1';
  return !rule.startsWith('power:${other}_');
}
