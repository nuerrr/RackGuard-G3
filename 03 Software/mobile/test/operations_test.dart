import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:rackguard/main.dart';
import 'package:shared_preferences/shared_preferences.dart';

String get now => DateTime.now().toUtc().toIso8601String();
Record field(dynamic value) => {'value': value, 'at': now};

class PhoneApi extends Api {
  PhoneApi({this.simulated = false, this.problem = true})
    : super('https://api.example', '');
  final bool simulated;
  bool problem;
  bool confirmed = false;
  String? requestMode;
  String? outcome;
  int posts = 0;
  int polls = 0;
  int acknowledgements = 0;
  int overviewCount = 0;

  Record account(String role) => {
    'role': role,
    'mode': simulated ? 'simulation' : 'live',
    'grafana': 'https://charts.example/d/room',
    'capabilities': {'full_cooling': true, 'smart_cooling': true},
  };
  Record get cooling => {
    'mode': confirmed ? 'full' : 'smart',
    'status': outcome ?? (requestMode == null ? 'idle' : 'waiting'),
    'requested_mode': requestMode,
    'simulated': simulated,
    'elapsed_s': 4,
  };
  Record get power => {
    'id': 'power',
    'name': 'Cooling',
    'state': 'Online',
    'at': now,
    'readings': {
      'ac1_rpm': field(confirmed ? 2850 : 1900),
      'ac2_rpm': field(confirmed ? 2830 : 1850),
      'ac1_on': field(1),
      'ac2_on': field(1),
      'supply_c': field(18.5),
      'return_c': field(24.1),
    },
  };
  Record get rack => {
    'id': 'rack_02',
    'name': 'rack_02',
    'state': 'Online',
    'at': now,
    'readings': {
      'inlet_c': field(25.2),
      'outlet_c': field(28.4),
      'fan_rpm': field(problem ? 0 : 1200),
      'fan_failed': field(problem ? 1 : 0),
      'backup_on': field(problem ? 1 : 0),
      'backup_rpm': field(problem ? 1400 : 0),
      'fan_pwm': field(40),
      'rssi_dbm': field(-54),
      'stale_cmds': field(1),
      'tone_hz': field(500),
    },
  };
  Record get incident => {
    'id': 'fan',
    'rule': 'rack_02:fan',
    'message': 'rack_02 fan fault (0 RPM)',
    'severity': 'warning',
    'active': true,
    'backup_running': true,
    'at': now,
    'can_ack': true,
    'team': 'Rack technician',
  };
  Record get today => {
    'it_wh': field(150),
    'cooling_wh': field(45),
    'saved_pct': field(0),
  };
  @override
  Future<Record> request(String path, {Record? body}) async {
    switch (path) {
      case '/v1/overview':
        overviewCount++;
        return {
          'nodes': [rack, power],
          'incidents': [if (problem) incident],
          'cooling': cooling,
          'today': today,
          'is_measured': false,
          'power': {
            'it_w': field(21),
            'cooling_w': field(9),
            'total_w': field(30),
            'ratio': field(1.43),
          },
        };
      case '/v1/energy':
        return {'today': today, 'is_measured': false};
      case '/v1/incidents/fan':
        if (body != null) acknowledgements++;
        return incident;
      case '/v1/nodes/power':
        return {'node': power, 'predictions': {}, 'history': []};
      case '/v1/nodes/rack_02':
        return {
          'node': rack,
          'predictions': {
            'eta_overheat_min': field(-1),
            'fan_health_pct': field(-1),
            'model_ready': field(0),
            'learn_minutes': field(30),
            'learn_needed': field(90),
            'inlet_expected_c': field(26.1),
            'eta_noise_min': field(-1),
            'anomaly_score': field(.75),
          },
          'history': [
            {'field': 'inlet_c', 'value': 25.2, 'at': '2026-12-26T04:02:00Z'},
            {'field': 'outlet_c', 'value': 42, 'at': '2026-12-26T04:01:00Z'},
            {'field': 'inlet_c', 'value': 24, 'at': '2026-12-26T04:00:00Z'},
          ],
        };
      case '/v1/cooling':
        if (body != null) {
          posts++;
          requestMode = body['mode'];
          outcome = null;
        } else {
          polls++;
          confirmed = requestMode == 'full';
          outcome = confirmed ? 'confirmed' : 'restored';
        }
        return cooling;
      default:
        throw StateError('Unexpected request $path');
    }
  }
}

Future<void> launch(
  WidgetTester tester,
  PhoneApi api,
  String role, {
  double width = 390,
}) async {
  tester.view.physicalSize = Size(width, 844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(
    MaterialApp(
      home: Console(
        api: api,
        account: api.account(role),
        notifications: false,
        setNotifications: (_) async {},
        logout: () async {},
      ),
      theme: rackGuardTheme,
    ),
  );
  await tester.pumpAndSettle();
}

Future<void> tap(WidgetTester tester, String label) async {
  final finder = find.text(label).first;
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

class TicketApi extends Api {
  TicketApi(this.ticket) : super(usbSimulation, 'fixture');
  final String ticket;
  @override
  Future<Record> request(String path, {Record? body}) async {
    expect(path, '/v1/dashboard-ticket');
    expect(body, isEmpty);
    return {'ticket': ticket};
  }
}

void main() {
  test('Only paired local dashboards get a login handoff', () {
    final api = Api(usbSimulation, '');
    final account = <String, dynamic>{
      'mode': 'simulation',
      'dashboard_handoff': true,
      'grafana': '$usbSimulation/grafana/d/rackguard-it-simulation',
    };
    expect(pairedDashboard(account, api, paired: true), isTrue);
    expect(pairedDashboard(account, api, paired: false), isFalse);
    expect(
      pairedDashboard(
        {...account, 'dashboard_handoff': false},
        api,
        paired: true,
      ),
      isFalse,
    );
    expect(
      pairedDashboard(
        {...account, 'grafana': 'https://example.org/d/a'},
        api,
        paired: true,
      ),
      isFalse,
    );
    expect(
      pairedDashboard(
        {
          ...account,
          'mode': 'live',
          'grafana': 'http://127.0.0.1:18765/d/rackguard-noc',
        },
        Api(usbLive, ''),
        paired: true,
      ),
      isTrue,
    );
    const wifi = 'http://192.168.5.6:28765';
    expect(
      pairedDashboard(
        {...account, 'grafana': '$wifi/grafana/d/sim'},
        Api(wifi, ''),
        paired: true,
      ),
      isTrue,
    );
    expect(pairedDashboard(account, Api(wifi, ''), paired: true), isFalse);
  });
  test('WebView handoff contains only a valid single-use ticket', () async {
    final ticket = 'ab' * 32;
    expect(await dashboardForm(TicketApi(ticket)), 'ticket=$ticket');
    await expectLater(
      dashboardForm(TicketApi('$ticket&next=x')),
      throwsFormatException,
    );
  });
  testWidgets(
    'operator sees the fault, online state, fresh backup advice and alert count',
    (tester) async {
      final api = PhoneApi();
      await launch(tester, api, 'NOC');
      expect(find.text('Operator'), findsOneWidget);
      expect(find.text('1 problem: Rack 2 main fan'), findsOneWidget);
      expect(find.text('Fan fault'), findsOneWidget);
      expect(find.text('Online'), findsWidgets);
      expect(find.text(backupGuidance), findsOneWidget);
      expect(find.text('1'), findsOneWidget);
      expect(find.text('Acknowledge incident'), findsOneWidget);
      expect(find.byTooltip('Open Grafana'), findsNothing);
      await tap(tester, 'Equipment');
      expect(find.text('Fan fault'), findsOneWidget);
      expect(find.text('Rack 2'), findsOneWidget);
      await tap(tester, 'Cooling');
      expect(find.text('1900 RPM'), findsOneWidget);
      expect(find.text('1850 RPM'), findsOneWidget);
      expect(find.text('Full cooling'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );
  testWidgets('cooling requires a named confirmation and a real fan result', (
    tester,
  ) async {
    final api = PhoneApi(problem: false);
    await launch(tester, api, 'HVAC', width: 340);
    expect(find.text('Rack 2'), findsNothing);
    await tap(tester, 'Full cooling');
    await tap(tester, 'Cancel');
    expect(api.posts, 0);
    await tap(tester, 'Full cooling');
    expect(api.posts, 0);
    await tap(tester, 'Start full cooling');
    expect(api.posts, 1);
    expect(api.requestMode, 'full');
    expect(find.text('Waiting for confirmation'), findsOneWidget);
    expect(find.text('Full cooling confirmed'), findsNothing);
    expect(find.text('Return to normal'), findsNothing);
    await tester.pump(const Duration(seconds: 2));
    await tester.pumpAndSettle();
    expect(api.polls, 1);
    expect(find.text('Full cooling confirmed'), findsOneWidget);
    expect(find.text('2850 RPM'), findsOneWidget);
    expect(find.text('Return to normal'), findsOneWidget);
    await tap(tester, 'Return to normal');
    expect(api.requestMode, 'smart');
    await tester.pump(const Duration(seconds: 2));
    await tester.pumpAndSettle();
    expect(find.text('Smart cooling restored'), findsOneWidget);
    expect(find.text('Return to normal'), findsNothing);
    await tester.pumpWidget(const SizedBox());
  });
  testWidgets(
    'simulated cooling stays clearly labeled and cannot imply physical confirmation',
    (tester) async {
      final api = PhoneApi(simulated: true);
      await launch(tester, api, 'NOC');
      await tap(tester, 'Full cooling');
      await tap(tester, 'Start full cooling');
      await tester.pump(const Duration(seconds: 2));
      await tester.pumpAndSettle();
      expect(find.text('Simulated'), findsOneWidget);
      expect(find.text('Simulated fan response'), findsOneWidget);
      expect(find.text('Full cooling confirmed'), findsNothing);
      expect(find.text('Return to normal'), findsNothing);
      await tester.pumpWidget(const SizedBox());
    },
  );
  testWidgets(
    'manager receives a summary and reports without sensor controls or acknowledgement',
    (tester) async {
      final api = PhoneApi();
      await launch(tester, api, 'MANAGER');
      expect(find.text('2 of 2 devices online'), findsOneWidget);
      expect(find.text('1 open problem'), findsOneWidget);
      expect(find.text('30 W'), findsOneWidget);
      expect(find.text('195 Wh'), findsOneWidget);
      expect(find.text(notMeasured), findsOneWidget);
      expect(find.textContaining('RPM'), findsNothing);
      expect(find.text('Full cooling'), findsNothing);
      expect(find.text('Acknowledge incident'), findsNothing);
      await tap(tester, 'Open report');
      expect(find.text('Energy'), findsOneWidget);
      expect(find.text('IT power'), findsOneWidget);
      expect(find.text('Cooling power'), findsOneWidget);
      expect(find.text('Energy ratio (total ÷ IT)'), findsOneWidget);
      expect(find.text(notMeasured), findsOneWidget);
      await tester.pageBack();
      await tester.pumpAndSettle();
      await tap(tester, 'Alerts');
      await tap(tester, 'Rack 2 fan fault');
      expect(find.text('Acknowledge incident'), findsNothing);
      expect(find.text('Not acknowledged yet'), findsOneWidget);
      expect(api.acknowledgements, 0);
      await tester.pumpWidget(const SizedBox());
    },
  );
  testWidgets(
    'rack technician gets measured samples and useful forecast labels',
    (tester) async {
      final api = PhoneApi();
      await launch(tester, api, 'IT');
      expect(find.text('Check Rack 2 main fan'), findsOneWidget);
      expect(find.text('Peak 25.2 °C · 2 readings'), findsOneWidget);
      expect(find.text('Full cooling'), findsNothing);
      await tap(tester, 'Equipment');
      expect(find.text('Cooling'), findsNothing);
      await tap(tester, 'Rack 2');
      expect(find.text('No overheating predicted'), findsOneWidget);
      expect(find.text('In 5 min: 26.1 °C'), findsOneWidget);
      await tester.drag(find.byType(ListView).first, const Offset(0, -520));
      await tester.pumpAndSettle();
      expect(find.text('AI is still learning'), findsOneWidget);
      expect(find.text('Learning: 30 of 90 minutes'), findsOneWidget);
      expect(find.text('Not enough data yet'), findsOneWidget);
      expect(find.textContaining('-1'), findsNothing);
      expect(find.text('Recent readings'), findsNothing);
      expect(find.text('Model ready'), findsNothing);
      expect(find.text('Advanced'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );
  testWidgets('unconfirmed command does not claim success', (tester) async {
    final api = PhoneApi(problem: false)
      ..outcome = 'unconfirmed'
      ..requestMode = 'full';
    await launch(tester, api, 'HVAC');
    expect(
      find.text('Full cooling not confirmed. Check the AC units.'),
      findsOneWidget,
    );
    expect(find.text('Full cooling confirmed'), findsNothing);
    await tester.pumpWidget(const SizedBox());
  });
  test('capabilities and server role both constrain each cooling action', () {
    final api = PhoneApi();
    for (final role in [
      'NOC',
      'NOC_LEAD',
      'IT',
      'HVAC',
      'MANAGER',
      'SECURITY',
    ]) {
      final account = api.account(role);
      final controller = CoolingController(api, account, () async {});
      controller.overview({'cooling': api.cooling}, 0);
      expect(
        controller.action,
        const ['NOC', 'NOC_LEAD', 'HVAC'].contains(role) ? 'full' : null,
      );
      controller.overview({
        'cooling': {...api.cooling, 'mode': 'full'},
      }, controller.revision);
      expect(
        controller.action,
        const ['NOC_LEAD', 'HVAC'].contains(role) ? 'smart' : null,
      );
      account['capabilities'] = {};
      expect(controller.action, isNull);
      controller.dispose();
    }
  });
  test(
    'backup text requires an active incident with verified running feedback',
    () {
      final api = PhoneApi();
      expect(guidance(api.incident), backupGuidance);
      for (final proof in [null, false]) {
        expect(
          guidance({...api.incident, 'backup_running': proof}),
          isNot(backupGuidance),
        );
      }
      expect(guidance({...api.incident, 'active': false}), isNull);
    },
  );
  test(
    'fresh readings, one-minute forecasts and signed measured comparisons',
    () {
      expect(valueFor('eta_overheat_min', 1), 'May reach 27 °C in 1 minute');
      expect(valueFor('eta_overheat_min', 2), 'May reach 27 °C in 2 minutes');
      expect(valueFor('fan_failed', 0), 'Normal');
      expect(comparison({'saved_pct': field(0)}, false), notMeasured);
      expect(comparison({'saved_pct': field(0)}, true), 'No difference');
      expect(comparison({'saved_pct': field(-8)}, true), '8% more');
      expect(
        liveNumber({
          'state': 'Online',
          'readings': {
            'fan_failed': {'value': 1, 'at': '2000-01-01T00:00:00Z'},
          },
        }, 'fan_failed'),
        isNull,
      );
    },
  );
  test('dashboard accepts configured origins without allowing cross-host navigation', () {
    Uri? target(
      String url, {
      String mode = 'simulation',
      String address = usbSimulation,
      bool paired = true,
    }) => grafanaUrl(
      {'mode': mode, 'grafana': url},
      Api(address, ''),
      paired: paired,
    );
    const viewer = 'http://127.0.0.1:28765/grafana/d/racks';
    final url = target(viewer)!;
    expect(
      dashboardNavigation(url, 'http://127.0.0.1:28765/grafana/login'),
      isTrue,
    );
    expect(dashboardNavigation(url, 'http://127.0.0.1:28765/v1/me'), isFalse);
    expect(
      dashboardNavigation(url, 'http://127.0.0.1:18765/grafana/login'),
      isFalse,
    );
    expect(dashboardNavigation(url, 'javascript:alert(1)'), isFalse);
    expect(dashboardNavigation(url, 'https://other.example/d/'), isFalse);
    expect(target(viewer, paired: false), isNull);
    expect(target(viewer, mode: 'live', address: usbLive), isNull);
    expect(
      target('http://127.0.0.1:18765/d/live', mode: 'live', address: usbLive),
      isNotNull,
    );
    expect(
      target('http://127.0.0.1:18766/d/live', mode: 'live', address: usbLive),
      isNull,
    );
    expect(target('http://other.example:28765/grafana/d/x'), isNull);
    expect(target('https://user@server.example/d/x'), isNull);
    expect(target('https://server.example/d/x', paired: false), isNotNull);
    expect(
      () => Api('https://api.example', '').endpoint('//other.example/leak'),
      throwsFormatException,
    );
  });
  test('live USB and simulated sign-ins cannot be interchanged', () {
    expect(matchesPairedSession(usbLive, 'live', live: true), isTrue);
    expect(
      matchesPairedSession(usbSimulation, 'simulation', live: false),
      isTrue,
    );
    expect(matchesPairedSession(usbLive, 'simulation', live: true), isFalse);
    expect(matchesPairedSession(usbSimulation, 'live', live: true), isFalse);
    expect(matchesPairedSession(usbLive, 'live', live: false), isFalse);
  });
  test('portable Wi-Fi pairs only to a private IPv4 simulator origin', () {
    expect(wifiSimulationOrigin(' 172.22.4.12 '), 'http://172.22.4.12:28765');
    expect(wifiSimulationOrigin('10.33.1.8'), 'http://10.33.1.8:28765');
    for (final host in [
      '8.8.8.8',
      '172.32.1.1',
      '127.0.0.1',
      '192.168.4.2:443',
      'https://192.168.4.2',
      '192.168.4.2.example.org',
      '192.168.4.2@evil.example',
    ]) {
      expect(wifiSimulationOrigin(host), isNull, reason: host);
    }
    const lan = 'http://192.168.7.15:28765';
    final api = Api(lan, '');
    expect(api.endpoint('/v1/me').origin, lan);
    expect(matchesPairedSession(lan, 'simulation', live: false), isTrue);
    expect(matchesPairedSession(lan, 'live', live: true), isFalse);
    expect(
      () => Api('http://192.168.7.15:8765', '').endpoint('/v1/me'),
      throwsFormatException,
    );
    expect(
      grafanaUrl(
        {'mode': 'simulation', 'grafana': '$lan/grafana/d/rack'},
        api,
        paired: true,
      ),
      isNotNull,
    );
    expect(
      grafanaUrl(
        {
          'mode': 'simulation',
          'grafana': 'http://192.168.7.15:9999/grafana/d/rack',
        },
        api,
        paired: true,
      ),
      isNull,
    );
  });
  testWidgets('reports owns the Grafana link and Cooling owns the AC pages', (
    tester,
  ) async {
    await launch(tester, PhoneApi(problem: false), 'NOC');
    expect(find.text('Open Grafana'), findsNothing);
    await tap(tester, 'Reports');
    expect(find.text('Open Grafana'), findsOneWidget);
    await tap(tester, 'Equipment');
    expect(find.text('AC1'), findsNothing);
    expect(find.text('AC2'), findsNothing);
    await tap(tester, 'Cooling');
    expect(find.text('Cooling units'), findsOneWidget);
    final ac1 = find.byKey(const ValueKey('cooling-unit-ac1'));
    await tester.ensureVisible(ac1);
    await tester.tap(ac1);
    await tester.pumpAndSettle();
    expect(find.text('1900 RPM'), findsOneWidget);
    expect(find.text('1850 RPM'), findsNothing);
    await tester.pumpWidget(const SizedBox());
  });
  testWidgets('electrical and security homes keep to their own measurements', (
    tester,
  ) async {
    final api = PhoneApi(problem: false);
    await launch(tester, api, 'ELEC');
    expect(find.text('Electrical technician'), findsOneWidget);
    expect(find.text('Power now'), findsOneWidget);
    expect(find.text('30 W'), findsOneWidget);
    expect(find.text('Full cooling'), findsNothing);
    await tester.pumpWidget(const SizedBox());
    await launch(tester, api, 'SECURITY');
    expect(find.text('Door access'), findsOneWidget);
    expect(find.text('Full cooling'), findsNothing);
    expect(find.textContaining('RPM'), findsNothing);
    await tap(tester, 'Rack 2');
    expect(find.text('Measured inlet temperature'), findsNothing);
    expect(find.textContaining('°C'), findsNothing);
    await tester.pumpWidget(const SizedBox());
  });
  testWidgets(
    'closed incident presents a measured result and hides simulated confirmation',
    (tester) async {
      final item = {
        ...PhoneApi().incident,
        'active': false,
        'at': '2026-12-26T08:00:00Z',
        'acknowledged_at': '2026-12-26T08:00:10Z',
        'acked_by': 'Test operator',
        'escalated_at': '2026-12-26T08:00:05Z',
        'escalated_to': 'NOC shift lead',
        'resolved_at': '2026-12-26T08:01:40Z',
        'resolution_message': 'The fan is working again.',
        'peak_inlet_c': 25.5,
        'verified_cooling_s': 4,
      };
      Future<void> show(String mode) async {
        await tester.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: ListView(
                children: incidentBody(item, PhoneApi(), {
                  'role': 'NOC',
                  'mode': mode,
                }, () {}),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();
      }

      await show('live');
      expect(find.text('The fan is working again.'), findsOneWidget);
      expect(find.text('10 s'), findsOneWidget);
      expect(find.text('4 s'), findsOneWidget);
      expect(find.text('25.5 °C'), findsOneWidget);
      expect(find.text('1 min 40 s'), findsOneWidget);
      await show('simulation');
      expect(find.text('4 s'), findsNothing);
      expect(find.text('Acknowledge incident'), findsNothing);
    },
  );
  if (simulator) {
    testWidgets(
      'paired build separates simulator codes from live USB pairing',
      (tester) async {
        SharedPreferences.setMockInitialValues({});
        final prefs = await SharedPreferences.getInstance();
        await tester.pumpWidget(RackGuard(preferences: prefs));
        await tester.pumpAndSettle();
        expect(find.text('Simulator access code'), findsOneWidget);
        await tester.enterText(find.byType(TextField), 'not-a-credential');
        await tap(tester, 'Live via USB');
        expect(find.text('USB pairing code'), findsOneWidget);
        expect(find.text('not-a-credential'), findsNothing);
        expect(prefs.getKeys(), isEmpty);
        await tester.pumpWidget(const SizedBox());
      },
    );
  }
}
