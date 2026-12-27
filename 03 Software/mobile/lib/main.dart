import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;

import 'package:firebase_auth/firebase_auth.dart';
import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:webview_flutter/webview_flutter.dart';

part 'values.dart';
part 'overview.dart';
part 'cooling.dart';
part 'equipment.dart';
part 'incidents.dart';
part 'reports.dart';

typedef Record = Map<String, dynamic>;
const accent = Color(0xff58e4cb);
const surface = Color(0xff142334);
const canvas = Color(0xff0b1420);
const muted = Color(0xffaab9ca);
const warning = Color(0xffffb25b);
const danger = Color(0xffff8b8c);
const simulator = bool.fromEnvironment('LOCAL_SIMULATOR');
const firebaseProject = String.fromEnvironment('FIREBASE_PROJECT_ID');
const defaultServer = String.fromEnvironment('RACKGUARD_API');

const usbLive = 'http://127.0.0.1:8765';
const usbSimulation = 'http://127.0.0.1:28765';

String? wifiSimulationOrigin(String input) {
  final host = input.trim();
  final ip = InternetAddress.tryParse(host);
  if (ip == null || ip.type != InternetAddressType.IPv4 || ip.address != host) {
    return null;
  }
  final bytes = ip.rawAddress;
  final private =
      bytes[0] == 10 ||
      (bytes[0] == 172 && bytes[1] >= 16 && bytes[1] <= 31) ||
      (bytes[0] == 192 && bytes[1] == 168);
  return private ? 'http://$host:28765' : null;
}

bool simulationOrigin(Uri uri) =>
    uri.scheme == 'http' &&
    (uri.origin == usbSimulation ||
        uri.origin == wifiSimulationOrigin(uri.host));

bool matchesPairedSession(String address, String? mode, {required bool live}) =>
    live
    ? address == usbLive && mode == 'live'
    : mode == 'simulation' &&
          (address == usbSimulation ||
              address ==
                  wifiSimulationOrigin(Uri.tryParse(address)?.host ?? ''));

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  String? setupError;
  if (!simulator) {
    try {
      if (firebaseProject.isEmpty) throw StateError('Firebase setup required.');
      await Firebase.initializeApp(
        options: const FirebaseOptions(
          apiKey: String.fromEnvironment('FIREBASE_API_KEY'),
          appId: String.fromEnvironment('FIREBASE_APP_ID'),
          messagingSenderId: String.fromEnvironment('FIREBASE_SENDER_ID'),
          projectId: firebaseProject,
        ),
      );
    } catch (_) {
      setupError = 'This build needs the RackGuard Firebase configuration.';
    }
  }
  final preferences = await SharedPreferences.getInstance();
  await Dashboard.clearSession();
  runApp(RackGuard(preferences: preferences, setupError: setupError));
}

class Api {
  Api(this.server, this.demoCode);
  final String server, demoCode;

  Uri endpoint(String path) {
    final uri = Uri.tryParse(server.trim());
    if (uri == null ||
        uri.host.isEmpty ||
        uri.userInfo.isNotEmpty ||
        uri.authority.contains('@') ||
        uri.hasQuery ||
        uri.hasFragment ||
        (uri.path.isNotEmpty && uri.path != '/') ||
        (uri.scheme != 'https' &&
            !(simulator &&
                uri.scheme == 'http' &&
                (uri.origin == usbLive || simulationOrigin(uri))))) {
      throw const FormatException(
        'Enter the HTTPS origin of your RackGuard API.',
      );
    }
    final target = uri.resolve(path);
    if (!path.startsWith('/') ||
        target.origin != uri.origin ||
        target.userInfo.isNotEmpty) {
      throw const FormatException('Invalid API path.');
    }
    return target;
  }

  Future<Record> request(String path, {Record? body}) async {
    final user = simulator ? null : FirebaseAuth.instance.currentUser;
    final token = simulator ? demoCode : await user?.getIdToken();
    if (token == null || token.isEmpty) {
      throw const FormatException('Sign in again.');
    }
    final client = HttpClient()..connectionTimeout = const Duration(seconds: 8);
    try {
      final request = await client.openUrl(
        body == null ? 'GET' : 'POST',
        endpoint(path),
      );
      request.followRedirects = false;
      request.headers.set(HttpHeaders.authorizationHeader, 'Bearer $token');
      if (body != null) {
        final payload = utf8.encode(jsonEncode(body));
        request.headers.contentType = ContentType.json;
        request.contentLength = payload.length;
        request.add(payload);
      }
      final response = await request.close().timeout(
        const Duration(seconds: 25),
      );
      final raw = await utf8.decoder
          .bind(response)
          .join()
          .timeout(const Duration(seconds: 15));
      final dynamic data;
      try {
        data = jsonDecode(raw);
      } on FormatException {
        throw const FormatException(
          'Unexpected reply. Check the RackGuard API address.',
        );
      }
      if (data is! Record) {
        throw const FormatException('Unexpected reply from RackGuard.');
      }
      if (response.statusCode != 200) {
        throw FormatException(data['error']?.toString() ?? 'Request failed.');
      }
      return data;
    } finally {
      client.close(force: true);
    }
  }
}

class RackGuard extends StatefulWidget {
  const RackGuard({super.key, required this.preferences, this.setupError});
  final SharedPreferences preferences;
  final String? setupError;

  @override
  State<RackGuard> createState() => _RackGuardState();
}

class _RackGuardState extends State<RackGuard> {
  final navigation = GlobalKey<NavigatorState>();
  late final TextEditingController server, email, password, laptopIp;
  StreamSubscription<RemoteMessage>? pushTap;
  StreamSubscription<String>? rotation;
  StreamSubscription<RemoteMessage>? foreground;
  String? userError, pendingIncident, pendingMode;
  Record? account;
  bool busy = false;
  bool notifications = false;
  bool liveUsb = false;
  bool wifi = false;
  String demoCode = '';
  Api get api => Api(server.text, demoCode);

  @override
  void initState() {
    super.initState();
    final savedServer = widget.preferences.getString('server');
    server = TextEditingController(
      text: simulator ? usbSimulation : savedServer ?? defaultServer,
    );
    laptopIp = TextEditingController(
      text: simulator
          ? (widget.preferences.getString('simulator_laptop_ip') ?? '')
          : '',
    );
    email = TextEditingController();
    password = TextEditingController();
    if (!simulator && widget.setupError == null) {
      pushTap = FirebaseMessaging.onMessageOpenedApp.listen(openMessage);
      foreground = FirebaseMessaging.onMessage.listen(
        (message) => showAlert(message),
      );
      // The Python sender uses registration tokens, not installation IDs.
      // ignore: deprecated_member_use
      rotation = FirebaseMessaging.instance.onTokenRefresh.listen((
        token,
      ) async {
        if (!notifications || account == null) return;
        try {
          await api.request(
            '/v1/device',
            body: {'token': token, 'enabled': true},
          );
        } catch (_) {}
      });
      unawaited(
        FirebaseMessaging.instance.getInitialMessage().then((message) {
          if (message != null && mounted) openMessage(message);
        }),
      );
      if (FirebaseAuth.instance.currentUser != null && server.text.isNotEmpty) {
        WidgetsBinding.instance.addPostFrameCallback(
          (_) => connect(restore: true),
        );
      }
    }
  }

  void showAlert(RemoteMessage message) {
    final context = navigation.currentContext;
    if (context == null ||
        account == null ||
        message.data['mode'] != account!['mode']) {
      return;
    }
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: const Text('New RackGuard alert'),
        action: SnackBarAction(
          label: 'View',
          onPressed: () => openMessage(message),
        ),
      ),
    );
  }

  void openMessage(RemoteMessage message) {
    final id = message.data['incident_id'];
    final mode = message.data['mode'];
    if (id is! String || !validId(id) || mode is! String) return;
    pendingIncident = id;
    pendingMode = mode;
    openPending();
  }

  void openPending() {
    if (account == null ||
        pendingIncident == null ||
        navigation.currentState == null) {
      return;
    }
    final id = pendingIncident!;
    pendingIncident = null;
    if (pendingMode != account!['mode']) return;
    navigation.currentState!.push(incidentRoute(api, id, account!));
  }

  void switchConnection({bool? live, bool? useWifi}) {
    if (busy) return;
    setState(() {
      liveUsb = live ?? liveUsb;
      wifi = useWifi ?? wifi;
      server.text = liveUsb ? usbLive : usbSimulation;
      password.clear();
      demoCode = '';
      userError = null;
    });
  }

  Future<void> connect({bool restore = false}) async {
    if (busy) return;
    setState(() {
      busy = true;
      userError = null;
    });
    try {
      if (simulator && wifi && !liveUsb) {
        final address = wifiSimulationOrigin(laptopIp.text);
        if (address == null) {
          throw const FormatException(
            'Enter the private laptop IPv4 address shown in the Wi-Fi simulator window.',
          );
        }
        server.text = address;
      }
      api.endpoint('/health');
      if (simulator) {
        demoCode = password.text.trim();
        if (demoCode.isEmpty) {
          throw FormatException(
            liveUsb
                ? 'Enter the pairing code from the live USB window.'
                : 'Enter the code from the simulator window.',
          );
        }
      } else if (!restore) {
        await FirebaseAuth.instance.signInWithEmailAndPassword(
          email: email.text.trim(),
          password: password.text,
        );
      }
      final details = await api.request('/v1/me');
      if (simulator &&
          !matchesPairedSession(
            server.text,
            nonempty(details['mode']),
            live: liveUsb,
          )) {
        throw const FormatException(
          'The server is in a different mode. Check your connection and sign in again.',
        );
      }
      if (simulator && wifi && !liveUsb) {
        await widget.preferences.setString(
          'simulator_laptop_ip',
          laptopIp.text.trim(),
        );
      } else if (!simulator) {
        await widget.preferences.setString('server', server.text.trim());
      }
      if (!mounted) return;
      setState(() {
        account = details;
        notifications =
            !simulator &&
            details['push'] == true &&
            (widget.preferences.getBool('push:${details['email']}') ?? false);
        password.clear();
      });
      if (notifications && !simulator) {
        unawaited(setNotifications(true).catchError((Object _) {}));
      }
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) openPending();
      });
    } catch (error) {
      if (!mounted) return;
      demoCode = '';
      setState(
        () => userError = error is FirebaseAuthException
            ? 'Sign-in failed. Check your credentials or try again later.'
            : liveUsb && error is! FormatException
            ? 'Check the USB cable and open the live USB window on the computer.'
            : wifi && error is! FormatException
            ? 'Check that the Wi-Fi simulator is open and both devices are on the same private network.'
            : describe(error),
      );
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> setNotifications(bool enabled) async {
    if (simulator || account == null) return;
    final messaging = FirebaseMessaging.instance;
    if (enabled) {
      final result = await messaging.requestPermission();
      if (result.authorizationStatus == AuthorizationStatus.denied) {
        throw const FormatException(
          'Allow notifications in Android settings first.',
        );
      }
    }
    // ignore: deprecated_member_use
    final token = await messaging.getToken();
    if (token == null) {
      throw const FormatException('Firebase did not return a device token.');
    }
    await api.request('/v1/device', body: {'token': token, 'enabled': enabled});
    await widget.preferences.setBool('push:${account!['email']}', enabled);
    if (mounted) setState(() => notifications = enabled);
  }

  Future<void> logout() async {
    await Dashboard.clearSession();
    if (!simulator) {
      if (notifications) {
        try {
          await setNotifications(false);
        } catch (_) {
          try {
            // ignore: deprecated_member_use
            await FirebaseMessaging.instance.deleteToken();
          } catch (_) {}
        }
      }
      await FirebaseAuth.instance.signOut();
    }
    if (!mounted) return;
    navigation.currentState?.popUntil((route) => route.isFirst);
    setState(() {
      account = null;
      notifications = false;
      demoCode = '';
    });
  }

  @override
  void dispose() {
    pushTap?.cancel();
    foreground?.cancel();
    rotation?.cancel();
    server.dispose();
    email.dispose();
    password.dispose();
    laptopIp.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => MaterialApp(
    navigatorKey: navigation,
    debugShowCheckedModeBanner: false,
    title: 'RackGuard',
    theme: rackGuardTheme,
    home: account == null
        ? Scaffold(
            body: SafeArea(
              child: Center(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.all(24),
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 440),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        const Align(
                          alignment: Alignment.centerLeft,
                          child: RackMark(size: 56),
                        ),
                        const SizedBox(height: 16),
                        const Text(
                          'RackGuard',
                          style: TextStyle(
                            fontSize: 40,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                        const Text(
                          'Data center operations',
                          style: TextStyle(fontSize: 18, color: Colors.white70),
                        ),
                        const SizedBox(height: 30),
                        if (simulator) ...[
                          SegmentedButton<bool>(
                            showSelectedIcon: false,
                            segments: const [
                              ButtonSegment(
                                value: false,
                                label: Text('Simulation'),
                                icon: Icon(Icons.science_outlined),
                              ),
                              ButtonSegment(
                                value: true,
                                label: Text('Live via USB'),
                                icon: Icon(Icons.usb_rounded),
                              ),
                            ],
                            selected: {liveUsb},
                            onSelectionChanged: busy
                                ? null
                                : (value) =>
                                      switchConnection(live: value.single),
                          ),
                          const SizedBox(height: 16),
                          Text(
                            liveUsb
                                ? 'Live equipment · USB only'
                                : 'Simulated equipment',
                            style: subheading,
                          ),
                          const SizedBox(height: 4),
                          Text(
                            liveUsb
                                ? 'Use the live pairing code from your computer. Cooling commands can affect real equipment.'
                                : 'Use the code from the simulator window. Your code determines your role.',
                            style: smallNote,
                          ),
                          if (!liveUsb)
                            SwitchListTile.adaptive(
                              contentPadding: EdgeInsets.zero,
                              value: wifi,
                              title: Text(
                                wifi ? 'Wi-Fi simulator' : 'USB simulator',
                              ),
                              onChanged: busy
                                  ? null
                                  : (enabled) =>
                                        switchConnection(useWifi: enabled),
                            ),
                          if (!liveUsb && wifi)
                            TextField(
                              controller: laptopIp,
                              enabled: !busy,
                              autocorrect: false,
                              enableSuggestions: false,
                              keyboardType: TextInputType.url,
                              decoration: const InputDecoration(
                                labelText: 'Laptop IPv4 address',
                                hintText: 'Shown in the Wi-Fi simulator window',
                              ),
                            ),
                          const SizedBox(height: 18),
                        ] else ...[
                          TextField(
                            controller: server,
                            enabled: !busy,
                            keyboardType: TextInputType.url,
                            decoration: const InputDecoration(
                              labelText: 'API address',
                            ),
                          ),
                          const SizedBox(height: 12),
                          TextField(
                            controller: email,
                            enabled: !busy,
                            keyboardType: TextInputType.emailAddress,
                            decoration: const InputDecoration(
                              labelText: 'Work email',
                            ),
                          ),
                          const SizedBox(height: 12),
                        ],
                        TextField(
                          controller: password,
                          enabled: !busy,
                          autocorrect: false,
                          enableSuggestions: false,
                          obscureText: true,
                          decoration: InputDecoration(
                            labelText: simulator
                                ? liveUsb
                                      ? 'USB pairing code'
                                      : 'Simulator access code'
                                : 'Password',
                          ),
                          onSubmitted: (_) {
                            if (widget.setupError == null) connect();
                          },
                        ),
                        if (widget.setupError != null || userError != null)
                          Padding(
                            padding: const EdgeInsets.only(top: 12),
                            child: Text(
                              widget.setupError ?? userError!,
                              style: const TextStyle(
                                color: Colors.orangeAccent,
                              ),
                            ),
                          ),
                        const SizedBox(height: 16),
                        FilledButton.icon(
                          icon: const Icon(Icons.login_rounded),
                          onPressed: busy || widget.setupError != null
                              ? null
                              : () => connect(),
                          label: Text(busy ? 'Connecting…' : 'Sign in'),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          )
        : Console(
            api: api,
            account: account!,
            notifications: notifications,
            setNotifications: setNotifications,
            logout: logout,
          ),
  );
}

final rackGuardTheme = ThemeData(
  brightness: Brightness.dark,
  dividerColor: const Color(0xff30465a),
  scaffoldBackgroundColor: canvas,
  colorScheme: const ColorScheme.dark(primary: accent, surface: surface),
  appBarTheme: const AppBarTheme(
    backgroundColor: canvas,
    surfaceTintColor: Colors.transparent,
  ),
  navigationBarTheme: const NavigationBarThemeData(
    backgroundColor: Color(0xff101d2c),
    indicatorColor: accent,
  ),
  filledButtonTheme: FilledButtonThemeData(
    style: FilledButton.styleFrom(
      minimumSize: buttonMin,
      shape: buttonShape,
      textStyle: const TextStyle(
        fontFamily: 'Roboto',
        fontSize: 16,
        fontWeight: FontWeight.w700,
      ),
      foregroundColor: canvas,
      backgroundColor: accent,
    ),
  ),
  outlinedButtonTheme: OutlinedButtonThemeData(
    style: OutlinedButton.styleFrom(
      minimumSize: buttonMin,
      shape: buttonShape,
      textStyle: const TextStyle(
        fontFamily: 'Roboto',
        fontSize: 16,
        fontWeight: FontWeight.w600,
      ),
      foregroundColor: accent,
      side: const BorderSide(color: accent),
    ),
  ),
  inputDecorationTheme: const InputDecorationTheme(
    border: OutlineInputBorder(),
  ),
  cardTheme: const CardThemeData(
    color: surface,
    elevation: 0,
    margin: EdgeInsets.only(bottom: 8),
    shape: RoundedRectangleBorder(
      borderRadius: BorderRadius.all(Radius.circular(16)),
    ),
  ),
  useMaterial3: true,
);

String describe(Object error) => error is FormatException
    ? error.message
    : simulator
    ? 'Check the connection and the RackGuard window on your computer.'
    : 'Connection interrupted. Check the API address and try again.';

class Detail extends StatefulWidget {
  const Detail({
    super.key,
    required this.title,
    required this.load,
    required this.render,
    this.simulated = false,
  });
  final bool simulated;
  final String title;
  final Future<Record> Function() load;
  final List<Widget> Function(Record, VoidCallback) render;
  @override
  State<Detail> createState() => _DetailState();
}

class _DetailState extends State<Detail> {
  Record? data;
  String? failure;
  bool loading = false;
  late final Timer timer;

  @override
  void initState() {
    super.initState();
    reload();
    timer = Timer.periodic(const Duration(seconds: 10), (_) {
      if (ModalRoute.of(context)?.isCurrent == true) reload();
    });
  }

  @override
  void dispose() {
    timer.cancel();
    super.dispose();
  }

  Future<void> reload() async {
    if (!mounted || loading) return;
    loading = true;
    try {
      final result = await widget.load();
      if (mounted) {
        setState(() {
          data = result;
          failure = null;
        });
      }
    } catch (error) {
      if (mounted) setState(() => failure = describe(error));
    } finally {
      loading = false;
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(widget.title),
      actions: [
        IconButton(
          onPressed: reload,
          tooltip: 'Refresh',
          icon: const Icon(Icons.refresh),
        ),
      ],
    ),
    body: failure != null
        ? Center(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(24),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(failure!, textAlign: TextAlign.center),
                  const SizedBox(height: 12),
                  OutlinedButton(onPressed: reload, child: const Text('Retry')),
                ],
              ),
            ),
          )
        : data == null
        ? const Center(child: CircularProgressIndicator())
        : RefreshIndicator(
            onRefresh: reload,
            child: ListView(
              physics: const AlwaysScrollableScrollPhysics(),
              padding: screenPadding(context),
              children: [
                if (widget.simulated)
                  const Align(
                    alignment: Alignment.centerLeft,
                    child: Padding(
                      padding: EdgeInsets.only(bottom: 10),
                      child: simulationBadge,
                    ),
                  ),
                ...widget.render(data!, reload),
              ],
            ),
          ),
  );
}

class Section extends StatelessWidget {
  const Section(this.text, {super.key});
  final String text;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 12, bottom: 10),
    child: Text(
      text,
      style: const TextStyle(fontSize: 22, fontWeight: FontWeight.bold),
    ),
  );
}

class StatusLabel extends StatelessWidget {
  const StatusLabel(
    this.text, {
    super.key,
    required this.color,
    required this.icon,
  });
  final String text;
  final Color color;
  final IconData icon;

  @override
  Widget build(BuildContext context) => DecoratedBox(
    decoration: BoxDecoration(
      color: color.withValues(alpha: 0.12),
      borderRadius: BorderRadius.circular(8),
    ),
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 15, color: color),
          const SizedBox(width: 6),
          Flexible(
            child: Text(
              text,
              style: TextStyle(color: color, fontWeight: FontWeight.w600),
            ),
          ),
        ],
      ),
    ),
  );
}

class RackMark extends StatelessWidget {
  const RackMark({super.key, required this.size});
  final double size;

  @override
  Widget build(BuildContext context) => SizedBox.square(
    dimension: size,
    child: const CustomPaint(painter: RackMarkPainter()),
  );
}

class RackMarkPainter extends CustomPainter {
  const RackMarkPainter();

  @override
  void paint(Canvas drawing, Size size) {
    drawing.save();
    drawing.scale(size.width / 64, size.height / 64);
    drawing.drawRRect(
      RRect.fromRectAndRadius(
        const Rect.fromLTWH(0, 0, 64, 64),
        const Radius.circular(15),
      ),
      Paint()..color = const Color(0xff173447),
    );
    final outline = Paint()
      ..color = accent
      ..strokeWidth = 2.6
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;
    drawing.drawPath(
      Path()
        ..moveTo(32, 12)
        ..lineTo(49, 18)
        ..lineTo(49, 32)
        ..quadraticBezierTo(49, 44, 32, 53)
        ..quadraticBezierTo(15, 44, 15, 32)
        ..lineTo(15, 18)
        ..close(),
      outline,
    );
    final rack = Paint()..color = accent;
    final light = Paint()..color = const Color(0xff173447);
    for (final y in [24.0, 32.0, 40.0]) {
      drawing.drawRRect(
        RRect.fromRectAndRadius(
          Rect.fromLTWH(23, y - 2.5, 18, 5),
          const Radius.circular(2),
        ),
        rack,
      );
      drawing.drawCircle(Offset(36.5, y), 1.15, light);
    }
    drawing.restore();
  }

  @override
  bool shouldRepaint(RackMarkPainter oldDelegate) => false;
}

class Line extends StatelessWidget {
  const Line(this.label, this.value, {super.key, this.color});
  final String label, value;
  final Color? color;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 11),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(
          child: Text(label, style: const TextStyle(color: muted)),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: Text(
            value,
            textAlign: TextAlign.end,
            style: TextStyle(
              color: color,
              fontWeight: FontWeight.w600,
              fontFeatures: const [FontFeature.tabularFigures()],
            ),
          ),
        ),
      ],
    ),
  );
}

class Panel extends StatelessWidget {
  const Panel({
    super.key,
    required this.children,
    this.tone,
    this.onTap,
    this.padding = 16,
  });
  final List<Widget> children;
  final Color? tone;
  final VoidCallback? onTap;
  final double padding;
  @override
  Widget build(BuildContext context) => Card(
    clipBehavior: Clip.antiAlias,
    color: tone == null
        ? surface
        : Color.alphaBlend(tone!.withValues(alpha: 0.065), surface),
    shape: RoundedRectangleBorder(
      borderRadius: BorderRadius.circular(16),
      side: BorderSide(
        color: tone?.withValues(alpha: 0.78) ?? const Color(0xff203346),
      ),
    ),
    child: InkWell(
      onTap: onTap,
      child: Padding(
        padding: EdgeInsets.all(padding),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: children,
        ),
      ),
    ),
  );
}

const smallNote = TextStyle(color: muted, fontSize: 13, height: 1.4);
const heading = TextStyle(
  fontSize: 23,
  height: 1.2,
  letterSpacing: -0.35,
  fontWeight: FontWeight.w700,
);
const subheading = TextStyle(fontSize: 17, fontWeight: FontWeight.w600);
const vGap = SizedBox(height: 8);
const buttonMin = Size.fromHeight(56);
const buttonShape = RoundedRectangleBorder(
  borderRadius: BorderRadius.all(Radius.circular(14)),
);
const simulationBadge = StatusLabel(
  'Simulation',
  color: accent,
  icon: Icons.science_outlined,
);
EdgeInsets screenPadding(BuildContext context) => EdgeInsets.fromLTRB(
  math.max(16, (MediaQuery.sizeOf(context).width - 640) / 2),
  10,
  math.max(16, (MediaQuery.sizeOf(context).width - 640) / 2),
  24,
);
