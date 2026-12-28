part of 'main.dart';

class Console extends StatefulWidget {
  const Console({
    super.key,
    required this.api,
    required this.account,
    required this.notifications,
    required this.setNotifications,
    required this.logout,
  });
  final Api api;
  final Record account;
  final bool notifications;
  final Future<void> Function(bool) setNotifications;
  final Future<void> Function() logout;
  @override
  State<Console> createState() => _ConsoleState();
}

class _ConsoleState extends State<Console> {
  int index = 0;
  int lastTab = 0;
  late Timer timer;
  bool fetching = false;
  String? error;
  Record? snapshot;
  Api get api => widget.api;
  String get role => nonempty(widget.account['role']) ?? '';
  bool get simulated => isSimulation(widget.account);
  bool get manager => role == 'MANAGER';
  bool get canViewEnergy =>
      const {'NOC', 'NOC_LEAD', 'MANAGER', 'HVAC', 'ELEC'}.contains(role) &&
      !const {'room', 'room-test'}.contains(widget.account['mode']);
  late final CoolingController cooling;
  Record? technicianDetail;
  bool get operations => role == 'NOC' || role == 'NOC_LEAD';
  List<Record> get incidents => rows(snapshot?['incidents']);
  List<Record> get activeIncidents {
    final items = incidents.where((item) => item['active'] == true).toList();
    items.sort((a, b) {
      const priority = {'critical': 0, 'warning': 1, 'info': 2};
      final severity = (priority[a['severity']] ?? 3).compareTo(
        priority[b['severity']] ?? 3,
      );
      if (severity != 0) return severity;
      return (b['at']?.toString() ?? '').compareTo(a['at']?.toString() ?? '');
    });
    return items;
  }

  List<Record> get nodes => rows(snapshot?['nodes']);
  Record? get power => nodes.where((n) => n['id'] == 'power').firstOrNull;
  Record? get focusRack {
    final racks = nodes.where(isRack);
    for (final item in activeIncidents) {
      final match = racks
          .where((rack) => matchesEquipment(ruleOf(item), rack['id'], null))
          .firstOrNull;
      if (match != null) return match;
    }
    return racks.where((n) => hasFanFault(n, activeIncidents)).firstOrNull ??
        racks.firstOrNull;
  }

  @override
  void initState() {
    super.initState();
    cooling = CoolingController(api, widget.account, refresh);
    refresh();
    timer = Timer.periodic(const Duration(seconds: 10), (_) {
      if (ModalRoute.of(context)?.isCurrent == true) refresh();
    });
  }

  @override
  void dispose() {
    timer.cancel();
    cooling.dispose();
    super.dispose();
  }

  Future<void> refresh() async {
    if (fetching || !mounted) return;
    fetching = true;
    final revision = cooling.revision;
    try {
      final result = await api.request('/v1/overview');
      if (!mounted) return;
      if (result['mode'] != null && result['mode'] != widget.account['mode']) {
        throw const FormatException('The backend mode changed. Sign in again.');
      }
      cooling.overview(result, revision);
      setState(() {
        error = null;
        snapshot = result;
      });
      if (role == 'IT' && index == 0 && focusRack != null) {
        final id = focusRack!['id'];
        try {
          final detail = await api.request('/v1/nodes/$id');
          if (mounted && asMap(detail['node'])['id'] == id) {
            setState(() => technicianDetail = detail);
          }
        } catch (_) {
          if (mounted) setState(() => technicianDetail = null);
        }
      }
    } catch (e) {
      if (!mounted) return;
      cooling.overview(const {}, revision, online: false);
      setState(() => error = describe(e));
    } finally {
      fetching = false;
    }
  }

  Future<void> openIncident(Record item) async {
    final id = nonempty(item['id']);
    if (id == null || !validId(id)) return;
    await Navigator.push(context, incidentRoute(api, id, widget.account));
    await refresh();
  }

  Future<void> openNode(Record node, [String? unit]) async {
    if (manager) return;
    final id = nonempty(node['id']);
    if (id == null || !validId(id)) return;
    await Navigator.push(
      context,
      MaterialPageRoute<void>(
        builder: (_) => Detail(
          title: unit?.toUpperCase() ?? nodeName(node),
          simulated: simulated,
          load: () async {
            final status = refresh();
            final data = await api.request('/v1/nodes/$id');
            await status;
            if (asMap(data['node'])['id'] != id) {
              throw const FormatException('Equipment data is unavailable.');
            }
            return data;
          },
          render: (data, _) => nodeDetails(
            data,
            role: role,
            unit: unit,
            incidents: error == null ? activeIncidents : [],
            openIncident: openIncident,
            openCoolingUnit: id == 'power' && unit == null
                ? (selected) => openNode(node, selected)
                : null,
            cooling: cooling,
          ),
        ),
      ),
    );
    await refresh();
  }

  void openReport() {
    if (!canViewEnergy) return;
    Navigator.push(
      context,
      MaterialPageRoute<void>(
        builder: (_) => Detail(
          title: 'Energy',
          simulated: simulated,
          load: () async {
            final overview = refresh();
            final data = await api.request('/v1/energy');
            await overview;
            return {
              'power': error == null ? (snapshot?['power']) : null,
              ...data,
            };
          },
          render: (data, _) =>
              energyBody(data, simulated: simulated, manager: manager),
        ),
      ),
    );
  }

  void showTab(int tab) {
    setState(() {
      index = tab;
      lastTab = tab;
    });
    if (tab == 0 && role == 'IT') refresh();
  }

  @override
  Widget build(BuildContext context) {
    final alertCount = activeIncidents.length;
    return PopScope(
      canPop: index == 0,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && index != 0) showTab(index == 4 ? lastTab : 0);
      },
      child: Scaffold(
        appBar: AppBar(
          titleSpacing: 16,
          title: Row(
            children: [
              const RackMark(size: 34),
              const SizedBox(width: 10),
              Flexible(
                child: Text(
                  index == 4 ? 'Settings' : 'RackGuard',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    fontWeight: FontWeight.w700,
                    letterSpacing: -.4,
                  ),
                ),
              ),
            ],
          ),
          actions: [
            IconButton(
              onPressed: refresh,
              tooltip: 'Refresh',
              icon: const Icon(Icons.refresh_rounded),
            ),
            IconButton(
              onPressed: () =>
                  index == 4 ? showTab(lastTab) : setState(() => index = 4),
              tooltip: index == 4 ? 'Close settings' : 'Settings',
              icon: Icon(index == 4 ? Icons.close : Icons.settings_outlined),
            ),
          ],
        ),
        bottomNavigationBar: NavigationBar(
          selectedIndex: index == 4 ? lastTab : index,
          onDestinationSelected: showTab,
          destinations: [
            const NavigationDestination(
              icon: Icon(Icons.grid_view_rounded),
              label: 'Home',
            ),
            const NavigationDestination(
              icon: Icon(Icons.dns_outlined),
              label: 'Equipment',
            ),
            NavigationDestination(
              icon: Badge(
                isLabelVisible: alertCount > 0 && error == null,
                backgroundColor:
                    activeIncidents.any((i) => i['severity'] == 'critical')
                    ? danger
                    : warning,
                textColor: canvas,
                label: Text(alertCount > 99 ? '99+' : '$alertCount'),
                child: const Icon(Icons.notifications_outlined),
              ),
              label: 'Alerts',
            ),
            const NavigationDestination(
              icon: Icon(Icons.analytics_outlined),
              label: 'Reports',
            ),
          ],
        ),
        body: SafeArea(
          bottom: false,
          child: RefreshIndicator(
            onRefresh: refresh,
            child: ListView(
              key: ValueKey(index),
              physics: const AlwaysScrollableScrollPhysics(),
              padding: screenPadding(context),
              children: [
                Wrap(
                  alignment: WrapAlignment.spaceBetween,
                  spacing: 8,
                  runSpacing: 8,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Text(
                      roleLabel(role),
                      style: const TextStyle(
                        fontWeight: FontWeight.w600,
                        color: muted,
                        fontSize: 15,
                      ),
                    ),
                    if (simulated)
                      simulationBadge
                    else if (widget.account['mode'] == 'live' && simulator)
                      const StatusLabel(
                        'Live via USB',
                        color: accent,
                        icon: Icons.usb_rounded,
                      ),
                  ],
                ),
                const SizedBox(height: 12),
                if (index == 4)
                  ...settings()
                else if (error != null) ...[
                  Panel(
                    tone: warning,
                    children: [
                      const Text('Connection lost', style: heading),
                      vGap,
                      Text(error!),
                    ],
                  ),
                  OutlinedButton.icon(
                    onPressed: refresh,
                    icon: const Icon(Icons.refresh),
                    label: const Text('Retry'),
                  ),
                ] else if (snapshot == null)
                  const LinearProgressIndicator()
                else
                  ...switch (index) {
                    0 => overview(),
                    1 => equipment(),
                    2 => alerts(),
                    _ => reports(),
                  },
              ],
            ),
          ),
        ),
      ),
    );
  }

  List<Widget> overview() {
    final active = activeIncidents;
    final online = nodes.where((node) => node['state'] == 'Online').length;
    final current = latest(nodes.map((node) => node['at']));
    final racks = nodes.where((n) => isRack(n) && (operations || role == 'IT'));
    final hottest = [
      for (final rack in racks)
        if (liveNumber(rack, 'inlet_c') case final num value)
          (node: rack, temperature: value),
    ]..sort((a, b) => b.temperature.compareTo(a.temperature));
    final ac = power;
    final primary = active.firstOrNull;
    final fan = racks.where((n) => hasFanFault(n, active)).firstOrNull;
    final isHot = hottest.isNotEmpty && hottest.first.temperature >= 27;
    final rising = hottest.isNotEmpty && hottest.first.temperature > 25.5;
    final mustAcknowledge =
        primary != null && canAcknowledge(primary, widget.account);
    final equipmentStatus = nodes.isEmpty
        ? 'Waiting for equipment'
        : '$online of ${nodes.length} devices online';
    final nonReporting = nodes.where((n) => n['state'] != 'Online').firstOrNull;
    return [
      if (manager)
        ...managerHome(equipmentStatus, active)
      else ...[
        if (primary != null) ...[
          problemPanel(primary, active.length),
          if (mustAcknowledge) ...[
            AcknowledgeButton(
              key: ValueKey(primary['id']),
              api: api,
              id: primary['id'],
              reload: refresh,
            ),
            vGap,
          ],
        ] else if (fan != null)
          Panel(
            tone: warning,
            onTap: () => openNode(fan),
            children: [
              Text('${nodeName(fan)} main fan fault', style: heading),
              vGap,
              const Text('Check the main fan and verify backup airflow.'),
            ],
          )
        else if (isHot)
          Panel(
            tone: danger,
            onTap: () => openNode(hottest.first.node),
            children: [
              Text(
                '${nodeName(hottest.first.node)} · Too hot now',
                style: heading,
              ),
              vGap,
              const Text('Check airflow at the rack.'),
            ],
          )
        else if (role != 'HVAC' || ac == null)
          Panel(
            children: [
              Row(
                children: [
                  Icon(
                    nonReporting != null
                        ? Icons.sensors_off_rounded
                        : nodes.isEmpty
                        ? Icons.sensors_rounded
                        : Icons.check_circle_outline_rounded,
                    color: nonReporting != null ? warning : accent,
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      nonReporting != null
                          ? '${nodeName(nonReporting)} · ${nonReporting['state']}'
                          : nodes.isEmpty
                          ? 'Waiting for readings'
                          : 'No active alerts',
                      style: heading,
                    ),
                  ),
                ],
              ),
              if (nodes.isNotEmpty) ...[
                vGap,
                Text(equipmentStatus, style: smallNote),
              ],
            ],
          ),
        if (role == 'HVAC')
          CoolingPanel(
            controller: cooling,
            power: ac,
            mainAction: !mustAcknowledge,
            onOpen: ac == null ? null : () => openNode(ac),
          ),
        if (operations &&
            ac != null &&
            (primary != null ||
                fan != null ||
                rising ||
                cooling.increasing ||
                cooling.status != 'idle' ||
                cooling.mode == 'full')) ...[
          CoolingPanel(
            controller: cooling,
            power: ac,
            compact: true,
            mainAction: !mustAcknowledge,
            onOpen: () => openNode(ac),
          ),
          vGap,
        ],
        if (active.length > 1) ...[
          const Section('Also open'),
          for (final item in active.skip(1).take(2))
            incidentTile(item, () => openIncident(item)),
          if (active.length > 3)
            TextButton(
              onPressed: () => showTab(2),
              child: Text('View all ${active.length} alerts'),
            ),
        ],
        if ((role == 'IT' ? focusRack : null) case final Record selected)
          ...technicianHome(selected),
        if (role == 'SECURITY') ...securityHome(),
        if (role == 'ELEC') ...electricalHome(),
        if (operations) ...[
          const Section('Equipment'),
          for (final node in nodes)
            EquipmentTile(
              node,
              incidents: active,
              compact: true,
              onOpen: () => openNode(node),
            ),
          if (hottest.isNotEmpty)
            InletGauge(node: hottest.first.node, highlight: true),
        ],
      ],
      const SizedBox(height: 4),
      if (current != null)
        Center(
          child: Padding(
            padding: const EdgeInsets.only(top: 10),
            child: Text(updated(current), style: smallNote),
          ),
        ),
    ];
  }

  Widget problemPanel(Record item, int count) {
    final tone = alertColor(item);
    final who = acknowledgedBy(item);
    final fan = kindOf(item) == 'fan';
    final name = alertEquipment(item);
    final title = role == 'IT' && fan
        ? 'Check $name main fan'
        : count == 1 && fan
        ? '1 problem: $name main fan'
        : incidentTitle(item);
    return Panel(
      tone: tone,
      onTap: () => openIncident(item),
      children: [
        Row(
          children: [
            Icon(alertIcon(item), color: tone, size: 20),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                '${alertSeverity(item)}${count > 1 ? ' · $count open problems' : ''}',
                style: TextStyle(color: tone, fontWeight: FontWeight.w600),
              ),
            ),
            const Icon(Icons.chevron_right_rounded, color: muted),
          ],
        ),
        vGap,
        Text(title, style: heading),
        if (guidance(item) case final String hint) ...[
          vGap,
          Text(hint, style: const TextStyle(fontSize: 15, height: 1.35)),
        ],
        if (who != null || escalation(item) != null) ...[
          vGap,
          Text(
            [
              if (who != null) 'Acknowledged by $who' else 'Not acknowledged.',
              if (escalation(item) != null) escalation(item)!,
            ].join(' '),
            style: smallNote,
          ),
        ],
      ],
    );
  }

  List<Widget> technicianHome(Record node) {
    final detail = asMap(technicianDetail?['node'])['id'] == node['id']
        ? technicianDetail
        : null;
    final online = node['state'] == 'Online';
    return [
      Section(nodeName(node)),
      if (online) ...[
        Panel(
          padding: 0,
          onTap: () => openNode(node),
          children: [
            ...metrics(readings(node), [
              if (liveNumber(node, 'fan_rpm') != null) 'fan_rpm' else 'fan_run',
              'backup_on',
              'inlet_c',
              'outlet_c',
            ]),
          ],
        ),
        if (detail != null) MeasuredChart(rows(detail['history'])),
      ],
      for (final rack in nodes.where(isRack))
        EquipmentTile(
          rack,
          incidents: activeIncidents,
          onOpen: () => openNode(rack),
          compact: true,
        ),
    ];
  }

  List<Widget> securityHome() => [
    const Section('Door access'),
    for (final node in nodes.where((n) => n['id'] == 'room' || isRack(n)))
      DoorPanel(node, onOpen: () => openNode(node)),
  ];

  List<Widget> electricalHome() {
    final current = asMap(snapshot?['power']);
    final supply = power;
    final mains = supply == null ? null : liveNumber(supply, 'mains_ok');
    return [
      Panel(
        children: [
          const Text('Power now', style: smallNote),
          vGap,
          Text(totalPower(current), style: heading),
          if (mains != null)
            Line(
              'Mains power',
              valueFor('mains_ok', mains),
              color: mains == 0 ? danger : null,
            ),
          for (final key in ['it_w', 'cooling_w'])
            if (currentPower(current, key) case final num value)
              Line(titleFor(key), valueFor(key, value)),
        ],
      ),
      for (final node in nodes.where(isRack))
        if (liveNumber(node, 'power_w') case final num watts)
          Panel(
            padding: 0,
            onTap: () => openNode(node),
            children: [Line(nodeName(node), valueFor('power_w', watts))],
          ),
    ];
  }

  List<Widget> managerHome(String status, List<Record> active) {
    final today = asMap(snapshot?['today']);
    final power = asMap(snapshot?['power']);
    final priority = active.firstOrNull;
    final diff = comparison(
      today,
      !simulated && snapshot?['is_measured'] == true,
    );
    return [
      Panel(
        tone: priority == null ? null : alertColor(priority),
        onTap: () => showTab(2),
        children: [
          const Text('System now', style: smallNote),
          vGap,
          Text(status, style: heading),
          vGap,
          Row(
            children: [
              Icon(
                priority == null
                    ? Icons.check_circle_outline
                    : alertIcon(priority),
                color: priority == null ? accent : alertColor(priority),
                size: 20,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  active.isEmpty
                      ? 'No open problems'
                      : '${active.length} open ${active.length == 1 ? 'problem' : 'problems'}',
                  style: subheading,
                ),
              ),
              const Icon(Icons.chevron_right_rounded, color: muted),
            ],
          ),
          if (priority != null) ...[
            vGap,
            Text(incidentTitle(priority), style: smallNote),
          ],
        ],
      ),
      if (canViewEnergy) ...[
        Panel(
          children: [
            const Text('Power now', style: smallNote),
            vGap,
            Text(totalPower(power), style: heading),
          ],
        ),
        Panel(
          children: [
            const Text('Energy today', style: smallNote),
            vGap,
            Text(totalEnergy(today), style: heading),
            const Divider(height: 24),
            const Text(
              'Cooling compared with fixed high speed',
              style: smallNote,
            ),
            vGap,
            Text(diff, style: subheading),
          ],
        ),
        FilledButton.icon(
          onPressed: openReport,
          icon: const Icon(Icons.analytics_outlined),
          label: const Text('Open report'),
        ),
        vGap,
      ],
    ];
  }

  List<Widget> equipment() {
    final visible = nodes
        .where(
          (n) => switch (role) {
            'HVAC' => n['id'] == 'power',
            'IT' => isRack(n),
            'SECURITY' => n['id'] == 'room' || isRack(n),
            _ => true,
          },
        )
        .toList();
    return [
      const Section('Equipment'),
      if (visible.isEmpty) const Text('No equipment readings are available.'),
      for (final node in visible) ...[
        if (role == 'SECURITY')
          DoorPanel(node, onOpen: () => openNode(node))
        else
          EquipmentTile(
            node,
            incidents: activeIncidents,
            compact: manager,
            onOpen: manager ? null : () => openNode(node),
          ),
      ],
    ];
  }

  List<Widget> alerts() {
    final history = incidents.where((item) => item['active'] != true).toList();
    return [
      const Section('Active alerts'),
      if (activeIncidents.isEmpty) const Text('No active alerts.'),
      for (final item in activeIncidents)
        incidentTile(item, () => openIncident(item), showGuidance: !manager),
      const SizedBox(height: 12),
      ExpansionTile(
        title: const Text('Alert history'),
        children: [
          if (history.isEmpty)
            const ListTile(title: Text('No past alerts to show.')),
          for (final item in history)
            incidentTile(item, () => openIncident(item)),
        ],
      ),
    ];
  }

  List<Widget> reports() => [
    const Section('Reports'),
    if (canViewEnergy)
      Card(
        child: ListTile(
          leading: const Icon(Icons.bolt, color: accent),
          title: const Text('Energy', style: subheading),
          subtitle: const Text(
            'Power now, energy today and cooling comparison',
            style: smallNote,
          ),
          trailing: const Icon(Icons.chevron_right_rounded, color: muted),
          onTap: openReport,
        ),
      ),
    GrafanaLink(widget.account, api),
    if (!canViewEnergy)
      Card(
        child: ListTile(
          leading: const Icon(Icons.history, color: accent),
          title: const Text('Incident history'),
          trailing: const Icon(Icons.chevron_right_rounded, color: muted),
          onTap: () => showTab(2),
        ),
      ),
  ];
  List<Widget> settings() => [
    const Section('Account'),
    Line('User', widget.account['email'] ?? 'Signed in'),
    Line('Role', roleLabel(role)),
    Line(
      'Connection',
      error != null
          ? 'Offline'
          : snapshot == null
          ? 'Connecting'
          : 'Connected',
    ),
    Line('Backend', api.server),
    const Line('Version', '1.5.2'),
    if (nonempty(widget.account['delivery']) case final String delivery)
      Padding(
        padding: const EdgeInsets.all(14),
        child: Text(delivery, style: smallNote),
      ),
    if (!simulator)
      SwitchListTile(
        value: widget.notifications,
        title: const Text('Critical and warning notifications'),
        subtitle: widget.account['push'] == true
            ? null
            : const Text('Push delivery is unavailable in this session.'),
        onChanged: widget.account['push'] == true
            ? (value) async {
                try {
                  await widget.setNotifications(value);
                } catch (e) {
                  if (mounted) {
                    ScaffoldMessenger.of(context)
                        .showSnackBar(SnackBar(content: Text(describe(e))));
                  }
                }
              }
            : null,
      ),
    OutlinedButton.icon(
      onPressed: widget.logout,
      icon: const Icon(Icons.logout),
      label: const Text('Sign out'),
    ),
  ];
}
