// SPDX-License-Identifier: GPL-3.0-or-later
//
// bigOS Updates.  The sandboxed Flutter UI talks only to bigos-updated
// through the reusable bigos_update FFI plugin; it has no network, no root,
// no pacman and no pacman capability.  The daemon verifies signed channel
// manifests before staging or installing anything.
import 'dart:async';

import 'package:bigos_update/bigos_update.dart';
import 'package:flutter/material.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:metro_ui/metro_ui.dart';

const bool _frameStats = bool.fromEnvironment('BIGOS_FRAME_STATS');

void _startFrameStats() {
  WidgetsFlutterBinding.ensureInitialized();
  var frames = 0;
  var buildUs = 0;
  var rasterUs = 0;
  var totalUs = 0;
  var worstBuildUs = 0;
  var worstRasterUs = 0;
  void report(Timer _) {
    if (frames == 0) return;
    final view = WidgetsBinding.instance.platformDispatcher.views.first;
    final physical = view.physicalSize;
    final dpr = view.devicePixelRatio;
    // stdout -> systemd journal; the release build has no other diagnostics.
    // ignore: avoid_print
    print(
      'BIGOS_FRAME_STATS n=$frames dpr=$dpr '
      'physical=${physical.width.round()}x${physical.height.round()} '
      'avg_build_us=${buildUs ~/ frames} avg_raster_us=${rasterUs ~/ frames} '
      'avg_total_us=${totalUs ~/ frames} '
      'worst_build_us=$worstBuildUs worst_raster_us=$worstRasterUs',
    );
    frames = buildUs = rasterUs = totalUs = worstBuildUs = worstRasterUs = 0;
  }

  Timer.periodic(const Duration(seconds: 1), report);
  SchedulerBinding.instance.addTimingsCallback((timings) {
    for (final timing in timings) {
      final build = timing.buildDuration.inMicroseconds;
      final raster = timing.rasterDuration.inMicroseconds;
      final total = timing.totalSpan.inMicroseconds;
      frames++;
      buildUs += build;
      rasterUs += raster;
      totalUs += total;
      if (build > worstBuildUs) worstBuildUs = build;
      if (raster > worstRasterUs) worstRasterUs = raster;
    }
  });
}

void main() {
  if (_frameStats) {
    _startFrameStats();
  }
  runApp(const BigosUpdatesApp());
}

class BigosUpdatesApp extends StatelessWidget {
  const BigosUpdatesApp({super.key, this.client});

  final BigosUpdateClient? client;

  @override
  Widget build(BuildContext context) {
    final updateClient = client ?? BigosUpdateClient();
    return MaterialApp(
      title: 'Updates',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        brightness: Brightness.dark,
        scaffoldBackgroundColor: const Color(0xFF1D1D1D),
        useMaterial3: true,
        splashFactory: NoSplash.splashFactory,
      ),
      localizationsDelegates: const [
        GlobalMaterialLocalizations.delegate,
        GlobalWidgetsLocalizations.delegate,
        GlobalCupertinoLocalizations.delegate,
        MetroLocalizations.delegate,
      ],
      supportedLocales: MetroLocalizations.supportedLocales,
      home: MetroTheme(
        data: MetroThemeData.dark(accentColor: MetroColors.teal),
        highContrastData: MetroThemeData.highContrastDark(),
        child: UpdatesPage(client: updateClient),
      ),
    );
  }
}

class UpdatesPage extends StatefulWidget {
  const UpdatesPage({super.key, required this.client});

  final BigosUpdateClient client;

  @override
  State<UpdatesPage> createState() => _UpdatesPageState();
}

class _UpdatesPageState extends State<UpdatesPage> {
  UpdateStatus? _status;
  bool _loading = true;
  bool _actionBusy = false;
  bool _pollInFlight = false;
  String? _transportError;
  Timer? _pollTimer;

  @override
  void initState() {
    super.initState();
    unawaited(_loadInitial());
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    super.dispose();
  }

  Future<void> _loadInitial() async {
    try {
      final status = await widget.client.status();
      if (!mounted) return;
      setState(() {
        _status = status;
        _loading = false;
        _transportError = null;
      });
      if (status.channelConfigured &&
          status.phase == 'idle' &&
          status.lastChecked == null) {
        unawaited(_check());
      }
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _transportError = _friendlyError(error);
      });
    }
  }

  Future<void> _poll() async {
    if (_pollInFlight || !mounted) return;
    _pollInFlight = true;
    try {
      final status = await widget.client.status();
      if (mounted) {
        setState(() => _status = status);
      }
    } catch (_) {
      // Keep the last good snapshot while an operation is in flight.
    } finally {
      _pollInFlight = false;
    }
  }

  Future<void> _runStatusCommand(
    Future<UpdateStatus> Function() command, {
    bool poll = false,
  }) async {
    if (_actionBusy) return;
    setState(() {
      _actionBusy = true;
      _transportError = null;
    });
    if (poll) {
      _pollTimer?.cancel();
      _pollTimer = Timer.periodic(const Duration(milliseconds: 600), (_) {
        unawaited(_poll());
      });
    }
    try {
      final status = await command();
      if (!mounted) return;
      setState(() => _status = status);
    } catch (error) {
      String? refreshed;
      try {
        final status = await widget.client.status();
        if (mounted) setState(() => _status = status);
      } catch (_) {
        refreshed = _friendlyError(error);
      }
      if (mounted) {
        setState(() => _transportError = refreshed ?? _friendlyError(error));
      }
    } finally {
      _pollTimer?.cancel();
      _pollTimer = null;
      if (mounted) {
        setState(() => _actionBusy = false);
      }
    }
  }

  Future<void> _check() => _runStatusCommand(widget.client.check);

  Future<void> _download() => _runStatusCommand(widget.client.download, poll: true);

  Future<void> _install() async {
    final status = _status;
    final version = status?.available?.version ?? status?.staged?.version ?? '';
    final confirmed = await showMetroDialog<bool>(
      context: context,
      barrierDismissible: true,
      barrierLabel: 'Cancel install',
      builder: (dialogContext) => MetroDialog(
        title: const Text('Install update'),
        content: Text(
          'Install bigOS $version now?\n\n'
          'The system updater verifies the staged artifacts again and applies '
          'it in a system transaction with root privileges. Do not unplug power '
          'or remove the battery.',
        ),
        actions: [
          MetroButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Cancel'),
          ),
          MetroButton.accent(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('Install'),
          ),
        ],
      ),
    );
    if (confirmed == true) {
      await _runStatusCommand(widget.client.apply, poll: true);
    }
  }

  Future<void> _restart() async {
    final confirmed = await showMetroDialog<bool>(
      context: context,
      barrierDismissible: true,
      barrierLabel: 'Restart later',
      builder: (dialogContext) => MetroDialog(
        title: const Text('Restart now'),
        content: const Text(
          'Restart the device to finish applying the update?',
        ),
        actions: [
          MetroButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Later'),
          ),
          MetroButton.accent(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('Restart'),
          ),
        ],
      ),
    );
    if (confirmed == true) {
      await _runStatusCommand(widget.client.reboot);
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    if (_loading && _status == null) {
      return Scaffold(
        backgroundColor: theme.colors.background,
        body: const SafeArea(
          child: Center(
            child: MetroProgressRing(
              size: 56,
              semanticLabel: 'Connecting to update service',
            ),
          ),
        ),
      );
    }
    final status = _status;
    final busy = _actionBusy || (status?.isBusy ?? false);
    return Scaffold(
      backgroundColor: theme.colors.background,
      body: SafeArea(
        child: LayoutBuilder(
          builder: (context, constraints) {
            final contentWidth = constraints.maxWidth > 620 ? 560.0 : constraints.maxWidth;
            return Center(
              child: SizedBox(
                width: contentWidth,
                height: constraints.maxHeight,
                child: SingleChildScrollView(
                  padding: const EdgeInsets.fromLTRB(20, 18, 20, 28),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      _Header(status: status),
                      const SizedBox(width: double.infinity, height: 22),
                      if (_transportError != null) ...[
                        _MessagePanel(
                          icon: Icons.cloud_off,
                          color: theme.colors.error,
                          label: 'UPDATE SERVICE UNAVAILABLE',
                          message: _transportError!,
                        ),
                        const SizedBox(height: 14),
                      ],
                      if (status != null) ...[
                        _HeroPanel(status: status),
                        const SizedBox(height: 14),
                        if (status.hasError && status.error != null) ...[
                          _MessagePanel(
                            icon: Icons.error_outline,
                            color: theme.colors.error,
                            label: 'LAST OPERATION FAILED',
                            message: status.error!,
                          ),
                          const SizedBox(height: 14),
                        ],
                        if (status.notConfigured) ...[
                          _MessagePanel(
                            icon: Icons.cloud_off,
                            color: theme.colors.mutedForeground,
                            label: 'NO UPDATE CHANNEL',
                            message: status.message.isEmpty
                                ? 'No update channel is configured on this device. '
                                      'An administrator can configure /etc/bigos/update.conf.'
                                : status.message,
                          ),
                          const SizedBox(height: 14),
                        ],
                        if (status.available != null) ...[
                          _ReleasePanel(release: status.available!),
                          const SizedBox(height: 14),
                        ],
                        if (status.staged != null && !status.stagedReady && status.updateAvailable) ...[
                          _StagedNotice(staged: status.staged!),
                          const SizedBox(height: 14),
                        ],
                        _ActionArea(
                          status: status,
                          busy: busy,
                          onCheck: _check,
                          onDownload: _download,
                          onInstall: _install,
                          onRestart: _restart,
                        ),
                        const SizedBox(height: 22),
                        _DetailsPanel(status: status),
                        const SizedBox(height: 18),
                        Text(
                          'System updates are verified and installed by the system '
                          'updater service. This app has no root, no pacman and no '
                          'network access.',
                          style: theme.typography.caption.copyWith(height: 1.45),
                        ),
                      ] else ...[
                        _MessagePanel(
                          icon: Icons.cloud_off,
                          color: theme.colors.error,
                          label: 'UPDATE SERVICE UNAVAILABLE',
                          message: _transportError ??
                              'Could not reach bigos-updated. The system service may still be starting.',
                        ),
                        const SizedBox(height: 14),
                        SizedBox(
                          width: double.infinity,
                          height: 50,
                          child: MetroButton.accent(
                            onPressed: _loading ? null : _loadInitial,
                            child: const Text('Try again'),
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            );
          },
        ),
      ),
    );
  }
}

class _Header extends StatelessWidget {
  const _Header({required this.status});

  final UpdateStatus? status;

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'BIGOS SYSTEM',
                style: theme.typography.caption.copyWith(
                  letterSpacing: 2.0,
                  fontWeight: FontWeight.w600,
                  color: theme.colors.mutedForeground,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                'Software updates',
                style: theme.typography.header.copyWith(fontSize: 32, height: 1.08),
              ),
            ],
          ),
        ),
        const SizedBox(width: 12),
        Container(
          width: 52,
          height: 52,
          color: theme.colors.accent,
          child: Icon(Icons.system_update_alt, color: theme.colors.onAccent, size: 30),
        ),
      ],
    );
  }
}

class _HeroPanel extends StatelessWidget {
  const _HeroPanel({required this.status});

  final UpdateStatus status;

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    final info = _phaseInfo(theme, status);
    final available = status.available;
    final progress = status.progress;
    final showProgress = status.phase == 'downloading' || status.phase == 'installing';
    return Container(
      width: double.infinity,
      decoration: BoxDecoration(
        color: theme.colors.surface,
        border: Border(left: BorderSide(color: info.color, width: 5)),
      ),
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 18),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(info.icon, color: info.color, size: 22),
              const SizedBox(width: 9),
              Expanded(
                child: Text(
                  info.label,
                  style: theme.typography.caption.copyWith(
                    color: info.color,
                    fontWeight: FontWeight.w700,
                    letterSpacing: 1.6,
                  ),
                ),
              ),
              if (status.isBusy)
                MetroProgressRing(size: 20, color: info.color, semanticLabel: 'Working'),
            ],
          ),
          const SizedBox(height: 10),
          Text(
            status.message.isNotEmpty ? status.message : info.fallbackMessage,
            style: theme.typography.title.copyWith(height: 1.25),
          ),
          const SizedBox(height: 14),
          Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text('INSTALLED', style: _microLabel(theme)),
                    const SizedBox(height: 3),
                    Text(
                      status.currentVersion.isEmpty ? 'unknown' : status.currentVersion,
                      style: theme.typography.subheader.copyWith(fontSize: 22),
                    ),
                  ],
                ),
              ),
              if (available != null)
                Flexible(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      Text('AVAILABLE', style: _microLabel(theme)),
                      const SizedBox(height: 3),
                      Text(
                        available.version,
                        textAlign: TextAlign.end,
                        style: theme.typography.subheader.copyWith(
                          fontSize: 22,
                          color: theme.colors.accent,
                        ),
                      ),
                    ],
                  ),
                )
              else if (status.staged != null)
                Flexible(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      Text('STAGED', style: _microLabel(theme)),
                      const SizedBox(height: 3),
                      Text(
                        status.staged!.version,
                        textAlign: TextAlign.end,
                        style: theme.typography.subheader.copyWith(
                          fontSize: 22,
                          color: theme.colors.accent,
                        ),
                      ),
                    ],
                  ),
                ),
            ],
          ),
          if (showProgress) ...[
            const SizedBox(height: 16),
            MetroProgressBar(
              value: progress,
              semanticLabel: status.phase == 'downloading' ? 'Download progress' : 'Install progress',
            ),
            if (progress != null) ...[
              const SizedBox(height: 6),
              Text(
                '${(progress.clamp(0.0, 1.0) * 100).round()}%',
                style: theme.typography.caption,
              ),
            ],
          ],
        ],
      ),
    );
  }
}

class _ReleasePanel extends StatelessWidget {
  const _ReleasePanel({required this.release});

  final UpdateRelease release;

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    return Container(
      width: double.infinity,
      color: theme.colors.surfaceVariant,
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  'VERSION ${release.version}',
                  style: theme.typography.caption.copyWith(
                    letterSpacing: 1.6,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
              Text(_formatBytes(release.totalBytes), style: theme.typography.caption),
            ],
          ),
          const SizedBox(height: 12),
          Text(
            release.notes.trim().isEmpty ? 'Signed system update.' : release.notes.trim(),
            style: theme.typography.body.copyWith(height: 1.42),
          ),
          if (release.artifacts.isNotEmpty) ...[
            const SizedBox(height: 14),
            const Divider(height: 1, color: Color(0x33FFFFFF)),
            const SizedBox(height: 10),
            ...release.artifacts.map(
              (artifact) => Padding(
                padding: const EdgeInsets.only(bottom: 7),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Icon(
                      artifact.kind == 'boot' ? Icons.memory : Icons.inventory_2_outlined,
                      size: 17,
                      color: theme.colors.mutedForeground,
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        artifact.name,
                        style: theme.typography.body.copyWith(fontSize: 13.5),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Text(_formatBytes(artifact.size), style: theme.typography.caption),
                  ],
                ),
              ),
            ),
          ],
          if (release.rebootRequired) ...[
            const SizedBox(height: 4),
            Row(
              children: [
                Icon(Icons.restart_alt, size: 18, color: theme.colors.accent),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    'A restart is required after installation.',
                    style: theme.typography.caption.copyWith(color: theme.colors.foreground),
                  ),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }
}

class _StagedNotice extends StatelessWidget {
  const _StagedNotice({required this.staged});

  final UpdateStaged staged;

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    return Container(
      width: double.infinity,
      color: theme.colors.surface,
      padding: const EdgeInsets.all(14),
      child: Row(
        children: [
          Icon(Icons.inventory_2_outlined, color: theme.colors.accent, size: 22),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              '${staged.version} is staged and verified '
              '(${staged.artifactCount} ${staged.artifactCount == 1 ? 'artifact' : 'artifacts'}, '
              '${_formatBytes(staged.totalBytes)}).',
              style: theme.typography.body,
            ),
          ),
        ],
      ),
    );
  }
}

class _ActionArea extends StatelessWidget {
  const _ActionArea({
    required this.status,
    required this.busy,
    required this.onCheck,
    required this.onDownload,
    required this.onInstall,
    required this.onRestart,
  });

  final UpdateStatus status;
  final bool busy;
  final VoidCallback onCheck;
  final VoidCallback onDownload;
  final VoidCallback onInstall;
  final VoidCallback onRestart;

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    Widget primary;
    Widget? secondary;
    if (status.installed && status.rebootRequired) {
      primary = _PrimaryButton(
        onPressed: busy ? null : onRestart,
        icon: Icons.restart_alt,
        label: 'Restart now',
      );
      secondary = _SecondaryButton(
        onPressed: busy ? null : onCheck,
        icon: Icons.refresh,
        label: 'Check again',
      );
    } else if (status.stagedReady) {
      primary = _PrimaryButton(
        onPressed: busy ? null : onInstall,
        icon: Icons.system_update_alt,
        label: 'Install update',
      );
      secondary = _SecondaryButton(
        onPressed: busy ? null : onCheck,
        icon: Icons.refresh,
        label: 'Check again',
      );
    } else if (status.updateAvailable) {
      primary = _PrimaryButton(
        onPressed: busy ? null : onDownload,
        icon: Icons.download,
        label: 'Download update',
      );
      secondary = _SecondaryButton(
        onPressed: busy ? null : onCheck,
        icon: Icons.refresh,
        label: 'Check again',
      );
    } else {
      primary = _PrimaryButton(
        onPressed: busy ? null : onCheck,
        icon: Icons.refresh,
        label: status.notConfigured ? 'Check for updates' : 'Check for updates',
      );
      secondary = null;
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        SizedBox(height: 52, child: primary),
        if (secondary != null) ...[
          const SizedBox(height: 10),
          SizedBox(height: 46, child: secondary),
        ],
        if (busy) ...[
          const SizedBox(height: 10),
          Text(
            status.message.isNotEmpty ? status.message : 'Working with the update service…',
            textAlign: TextAlign.center,
            style: theme.typography.caption,
          ),
        ],
      ],
    );
  }
}

class _PrimaryButton extends StatelessWidget {
  const _PrimaryButton({required this.onPressed, required this.icon, required this.label});

  final VoidCallback? onPressed;
  final IconData icon;
  final String label;

  @override
  Widget build(BuildContext context) {
    return MetroButton.accent(
      onPressed: onPressed,
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 21),
          const SizedBox(width: 9),
          Text(label),
        ],
      ),
    );
  }
}

class _SecondaryButton extends StatelessWidget {
  const _SecondaryButton({required this.onPressed, required this.icon, required this.label});

  final VoidCallback? onPressed;
  final IconData icon;
  final String label;

  @override
  Widget build(BuildContext context) {
    return MetroButton(
      onPressed: onPressed,
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 19),
          const SizedBox(width: 8),
          Text(label),
        ],
      ),
    );
  }
}

class _DetailsPanel extends StatelessWidget {
  const _DetailsPanel({required this.status});

  final UpdateStatus status;

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    final rows = <(IconData, String, String)>[
      (Icons.sell_outlined, 'Device target', status.target.isEmpty ? 'unknown' : status.target),
      (Icons.tune, 'Update channel', status.channel.isEmpty ? 'Not configured' : status.channel),
      if (status.installedVersion != null && status.installedVersion != status.currentVersion)
        (Icons.check_circle_outline, 'Installed this session', status.installedVersion!),
      if (status.lastChecked != null)
        (Icons.schedule, 'Last checked', _friendlyTimestamp(status.lastChecked!)),
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('DETAILS', style: theme.typography.caption.copyWith(
          letterSpacing: 1.8,
          fontWeight: FontWeight.w700,
          color: theme.colors.mutedForeground,
        )),
        const SizedBox(height: 8),
        Container(
          color: theme.colors.surface,
          child: Column(
            children: [
              for (final row in rows)
                MetroListTile(
                  onPressed: null,
                  leading: Icon(row.$1, color: theme.colors.mutedForeground),
                  title: Text(row.$2, style: theme.typography.caption),
                  subtitle: Text(row.$3, style: theme.typography.bodyStrong),
                ),
            ],
          ),
        ),
      ],
    );
  }
}

class _MessagePanel extends StatelessWidget {
  const _MessagePanel({
    required this.icon,
    required this.color,
    required this.label,
    required this.message,
  });

  final IconData icon;
  final Color color;
  final String label;
  final String message;

  @override
  Widget build(BuildContext context) {
    final theme = MetroTheme.of(context);
    return Container(
      width: double.infinity,
      decoration: BoxDecoration(
        color: theme.colors.surface,
        border: Border(left: BorderSide(color: color, width: 5)),
      ),
      padding: const EdgeInsets.all(14),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, color: color, size: 22),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  label,
                  style: theme.typography.caption.copyWith(
                    color: color,
                    fontWeight: FontWeight.w700,
                    letterSpacing: 1.4,
                  ),
                ),
                const SizedBox(height: 5),
                Text(message, style: theme.typography.body.copyWith(height: 1.38)),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

TextStyle _microLabel(MetroThemeData theme) => theme.typography.caption.copyWith(
      letterSpacing: 1.5,
      fontWeight: FontWeight.w600,
      color: theme.colors.mutedForeground,
    );

class _PhaseView {
  const _PhaseView({
    required this.label,
    required this.fallbackMessage,
    required this.color,
    required this.icon,
  });

  final String label;
  final String fallbackMessage;
  final Color color;
  final IconData icon;
}

_PhaseView _phaseInfo(MetroThemeData theme, UpdateStatus status) {
  final colors = theme.colors;
  switch (status.phase) {
    case 'update_available':
      return _PhaseView(
        label: 'UPDATE AVAILABLE',
        fallbackMessage: 'A signed update is available.',
        color: colors.accent,
        icon: Icons.system_update_alt,
      );
    case 'staged':
      return _PhaseView(
        label: 'READY TO INSTALL',
        fallbackMessage: 'The update is verified and ready to install.',
        color: colors.accent,
        icon: Icons.verified_outlined,
      );
    case 'downloading':
      return _PhaseView(
        label: 'DOWNLOADING UPDATE',
        fallbackMessage: 'Downloading and verifying artifacts…',
        color: MetroColors.amber,
        icon: Icons.download,
      );
    case 'installing':
      return _PhaseView(
        label: 'INSTALLING UPDATE',
        fallbackMessage: 'Applying the staged update…',
        color: MetroColors.amber,
        icon: Icons.settings,
      );
    case 'installed':
      return _PhaseView(
        label: 'UPDATE INSTALLED',
        fallbackMessage: 'The update has been installed.',
        color: colors.success,
        icon: Icons.check_circle,
      );
    case 'up_to_date':
      return _PhaseView(
        label: 'UP TO DATE',
        fallbackMessage: 'bigOS is up to date.',
        color: colors.success,
        icon: Icons.verified,
      );
    case 'checking':
      return _PhaseView(
        label: 'CHECKING FOR UPDATES',
        fallbackMessage: 'Verifying the signed update channel…',
        color: colors.accent,
        icon: Icons.sync,
      );
    case 'rebooting':
      return _PhaseView(
        label: 'RESTARTING',
        fallbackMessage: 'Restarting the device…',
        color: colors.accent,
        icon: Icons.restart_alt,
      );
    case 'error':
      return _PhaseView(
        label: 'UPDATE CHECK FAILED',
        fallbackMessage: 'The updater could not complete the last operation.',
        color: colors.error,
        icon: Icons.error_outline,
      );
    case 'not_configured':
      return _PhaseView(
        label: 'UPDATE CHANNEL NOT CONFIGURED',
        fallbackMessage: 'No update channel is configured on this device.',
        color: colors.mutedForeground,
        icon: Icons.cloud_off,
      );
    default:
      return _PhaseView(
        label: 'UPDATER READY',
        fallbackMessage: 'Check the signed update channel for a newer version.',
        color: colors.mutedForeground,
        icon: Icons.update,
      );
  }
}

String _friendlyError(Object error) {
  final text = error.toString();
  if (text.contains('connect: No such file or directory')) {
    return 'The bigos-updated service is not running yet.';
  }
  if (text.contains('connect: Connection refused')) {
    return 'The bigos-updated service is not accepting connections.';
  }
  if (text.contains('connect: Permission denied')) {
    return 'This app is not authorized to use the update service.';
  }
  return text.replaceFirst('Exception: ', '');
}

String _friendlyTimestamp(String value) {
  var text = value.trim();
  if (text.endsWith('Z')) text = text.substring(0, text.length - 1);
  text = text.replaceFirst('T', ' ');
  return text.isEmpty ? 'unknown' : text;
}

String _formatBytes(int bytes) {
  if (bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  var value = bytes.toDouble();
  var unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  final decimals = unit == 0 ? 0 : (value >= 10 ? 1 : 2);
  return '${value.toStringAsFixed(decimals)} ${units[unit]}';
}
