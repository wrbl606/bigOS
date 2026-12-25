import 'package:bigos_update/bigos_update.dart';
import 'package:bigos_updates/main.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeTransport implements UpdateTransport {
  _FakeTransport(this.responses);
  final List<Map<String, Object?>> responses;
  final List<Map<String, Object?>> requests = [];

  @override
  Future<Map<String, Object?>> request(
    Map<String, Object?> request, {
    Duration timeout = const Duration(seconds: 20),
  }) async {
    requests.add(request);
    if (responses.isEmpty) {
      return {'ok': false, 'error': 'no fake response'};
    }
    return responses.removeAt(0);
  }
}

Map<String, Object?> _statusResponse({
  String phase = 'up_to_date',
  Map<String, Object?>? available,
  Map<String, Object?>? staged,
  double? progress,
  bool busy = false,
  bool rebootRequired = false,
}) {
  return {
    'protocol': 1,
    'ok': true,
    'status': {
      'phase': phase,
      'current_version': '0.2.3-BETA-1.3',
      'target': 'samsung-starlte',
      'channel': 'stable',
      'channel_url': 'https://updates.example/stable/samsung-starlte/manifest.json',
      'channel_configured': true,
      'available': available,
      'staged': staged,
      'progress': progress,
      'error': phase == 'error' ? 'signature verification failed' : null,
      'message': phase == 'error'
          ? 'The update manifest failed verification.'
          : 'bigOS 0.2.3-BETA-1.3 is up to date.',
      'last_checked': '2026-12-25T12:00:00Z',
      'busy': busy,
      'reboot_required': rebootRequired,
    },
  };
}

void main() {
  testWidgets('shows up-to-date status and checks again', (tester) async {
    final transport = _FakeTransport([
      _statusResponse(),
      _statusResponse(),
    ]);
    await tester.pumpWidget(BigosUpdatesApp(client: BigosUpdateClient(transport: transport)));
    await tester.pumpAndSettle();

    expect(find.text('Software updates'), findsOneWidget);
    expect(find.text('UP TO DATE'), findsOneWidget);
    expect(find.text('0.2.3-BETA-1.3'), findsWidgets);
    expect(find.text('Check for updates'), findsOneWidget);

    await tester.tap(find.text('Check for updates'));
    await tester.pumpAndSettle();
    expect(transport.requests.where((r) => r['cmd'] == 'check'), isNotEmpty);
  });

  testWidgets('shows available release and starts download', (tester) async {
    final available = {
      'schema': 1,
      'target': 'samsung-starlte',
      'channel': 'stable',
      'version': '0.2.4',
      'min_version': '0.2.0',
      'notes': 'Security update and updater readiness.',
      'created_at': '2026-12-25T10:00:00Z',
      'reboot_required': true,
      'artifacts': [
        {
          'kind': 'package',
          'name': 'bigos-updates',
          'url': 'artifacts/bigos-updates-0.2.4-1-aarch64.pkg.tar.zst',
          'sha256': 'a' * 64,
          'size': 2048,
          'filename': 'bigos-updates-0.2.4-1-aarch64.pkg.tar.zst',
        },
      ],
    };
    final transport = _FakeTransport([
      _statusResponse(phase: 'update_available', available: available),
      _statusResponse(
        phase: 'staged',
        available: available,
        staged: {
          'version': '0.2.4',
          'artifacts': [
            {'name': 'bigos-updates', 'size': 2048},
          ],
        },
      ),
    ]);
    await tester.pumpWidget(BigosUpdatesApp(client: BigosUpdateClient(transport: transport)));
    await tester.pumpAndSettle();

    expect(find.text('UPDATE AVAILABLE'), findsOneWidget);
    expect(find.text('VERSION 0.2.4'), findsOneWidget);
    expect(find.text('Security update and updater readiness.'), findsOneWidget);
    expect(find.text('Download update'), findsOneWidget);

    await tester.tap(find.text('Download update'));
    await tester.pumpAndSettle();
    expect(transport.requests.where((r) => r['cmd'] == 'download'), isNotEmpty);
    expect(find.text('READY TO INSTALL'), findsOneWidget);
    expect(find.text('Install update'), findsOneWidget);
  });

  testWidgets('surfaces daemon errors and missing service', (tester) async {
    final transport = _FakeTransport([_statusResponse(phase: 'error')]);
    await tester.pumpWidget(BigosUpdatesApp(client: BigosUpdateClient(transport: transport)));
    await tester.pumpAndSettle();
    expect(find.text('UPDATE CHECK FAILED'), findsOneWidget);
    expect(find.text('signature verification failed'), findsOneWidget);
    expect(find.text('LAST OPERATION FAILED'), findsOneWidget);
  });
}
