import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:rackguard/main.dart';

class _ConsoleApi extends Api {
  _ConsoleApi() : super('https://rackguard.example', '');
  int acknowledgements = 0;
  bool confirmed = false;
  bool unreachable = false;

  final Record room = {
    'id': 'room',
    'name': 'Room Sensor',
    'state': 'Online',
    'at': '2026-12-25T12:04:00Z',
    'readings': {
      'temperature_c': {'value': 24.5},
      'humidity_pct': {'value': 45},
      'queue_len': {'value': 3},
    },
  };

  @override
  Future<Record> request(String path, {Record? body}) async {
    if (unreachable) throw const FormatException('Connection interrupted.');
    if (path == '/v1/incidents/sample-critical') {
      if (body != null) {
        acknowledgements++;
        return {'submitted': true};
      }
      return {
        'id': 'sample-critical',
        'rule': 'rack_01:hot',
        'active': true,
        'message': 'Rack 1 is overheating',
        'severity': 'critical',
        'team': 'NOC operations',
        'can_ack': !confirmed,
        'acked_by': confirmed ? 'Test operator' : null,
      };
    }
    if (path == '/v1/nodes/room') {
      return {'node': room, 'predictions': <String, dynamic>{}, 'history': []};
    }
    return {
      'nodes': [room],
      'incidents': [
        {
          'id': 'sample-warning',
          'active': true,
          'severity': 'warning',
          'rule': 'rack_02:fan',
          'message': 'Rack 2 fan fault',
        },
        {
          'id': 'sample-critical',
          'active': true,
          'severity': 'critical',
          'rule': 'rack_01:hot',
          'message': 'Rack 1 is overheating',
        },
        {
          'id': 'sample-history',
          'active': false,
          'severity': 'info',
          'rule': 'room:door_event',
          'message': 'Earlier door event',
        },
      ],
    };
  }
}

void main() {
  testWidgets(
    'phone overview prioritizes critical alerts and keeps diagnostics one tap away',
    (tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = _ConsoleApi();
      await tester.pumpWidget(
        MaterialApp(
          theme: rackGuardTheme,
          home: Console(
            api: api,
            account: const {'mode': 'simulation', 'role': 'NOC'},
            notifications: false,
            setNotifications: (_) async {},
            logout: () async {},
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('Simulation'), findsOneWidget);
      expect(
        tester.getTopLeft(find.text('Rack 1 is overheating')).dy,
        lessThan(tester.getTopLeft(find.text('Rack 2 fan fault')).dy),
      );
      expect(find.text('Earlier door event'), findsNothing);
      await tester.tap(find.text('Rack 1 is overheating'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Acknowledge incident'));
      await tester.pumpAndSettle();
      expect(api.acknowledgements, 1);
      expect(find.text('Waiting for confirmation…'), findsOneWidget);
      api.confirmed = true;
      await tester.pump(const Duration(seconds: 10));
      await tester.pumpAndSettle();
      expect(find.text('Test operator'), findsOneWidget);
      expect(find.text('Acknowledge incident'), findsNothing);
      await tester.pageBack();
      await tester.pumpAndSettle();

      await tester.tap(find.text('Alerts'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Alert history'));
      await tester.pumpAndSettle();
      expect(find.text('Earlier door event'), findsOneWidget);

      await tester.tap(find.widgetWithText(NavigationDestination, 'Equipment'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Room Sensor'));
      await tester.pumpAndSettle();
      expect(find.text('24.5 °C'), findsOneWidget);
      expect(find.text('Queued readings'), findsNothing);
      await tester.tap(find.text('Diagnostics and predictions'));
      await tester.pumpAndSettle();
      expect(find.text('Queued readings'), findsOneWidget);
      api.room['readings']['temperature_c']['value'] = 27.0;
      await tester.pump(const Duration(seconds: 10));
      await tester.pumpAndSettle();
      expect(find.text('27 °C'), findsOneWidget);
      expect(find.text('Queued readings'), findsOneWidget);
      api.unreachable = true;
      await tester.pump(const Duration(seconds: 10));
      await tester.pumpAndSettle();
      expect(find.text('Retry'), findsOneWidget);
      expect(find.text('27 °C'), findsNothing);
      api.unreachable = false;
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();
      expect(find.text('27 °C'), findsOneWidget);
      await tester.pageBack();
      await tester.pumpAndSettle();
      await tester.tap(find.byTooltip('Settings'));
      await tester.pumpAndSettle();
      expect(find.text('Settings'), findsOneWidget);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(find.text('Room Sensor'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );

  test('unit detail shows the correct unit and shared cooling alerts', () {
    expect(matchesEquipment('power:ac2_failed', 'power', 'ac1'), isFalse);
    expect(matchesEquipment('power:ac2_failed', 'power', 'ac2'), isTrue);
    expect(matchesEquipment('power:ac_off', 'power', 'ac1'), isTrue);
    expect(matchesEquipment('power:ac2_failed', 'power', null), isTrue);
    expect(matchesEquipment('room:door_open', 'power', 'ac1'), isFalse);
  });

  test('missing readings stay unavailable and reported zero is preserved', () {
    expect(valueFor('temperature_c', null), 'No data');
    expect(valueFor('temperature_c', 0), '0 °C');
    expect(valueFor('door_open', 0), 'Closed');
    expect(valueFor('door_open', 1), 'Open');
  });

  test(
    'backend address requires a valid origin and protects bearer tokens',
    () {
      final api = Api('https://rackguard.example', '');
      expect(
        api.endpoint('/v1/me').toString(),
        'https://rackguard.example/v1/me',
      );
      expect(
        () => Api('http://other.example', '').endpoint('/v1/me'),
        throwsFormatException,
      );
      expect(
        () => Api('https://user@rackguard.example', '').endpoint('/v1/me'),
        throwsFormatException,
      );
    },
  );
}
