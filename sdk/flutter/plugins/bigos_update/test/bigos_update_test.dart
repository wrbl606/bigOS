import 'package:bigos_update/bigos_update.dart';
import 'package:flutter_test/flutter_test.dart';

class FakeTransport implements UpdateTransport {
  FakeTransport(this.responses);
  final List<Map<String, Object?>> responses;
  final List<Map<String, Object?>> requests = [];
  final List<Duration> timeouts = [];

  @override
  Future<Map<String, Object?>> request(
    Map<String, Object?> request, {
    Duration timeout = const Duration(seconds: 20),
  }) async {
    requests.add(request);
    timeouts.add(timeout);
    if (responses.isEmpty) {
      throw StateError('no fake response');
    }
    return responses.removeAt(0);
  }
}

Map<String, Object?> sampleStatus({
  String phase = 'update_available',
  Map<String, Object?>? available,
  Map<String, Object?>? staged,
  String? error,
}) => {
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
    'progress': phase == 'downloading' ? 0.5 : null,
    'error': error,
    'message': 'Version 0.2.4 is available.',
    'last_checked': '2026-12-25T12:00:00Z',
    'busy': false,
    'reboot_required': false,
  },
};

void main() {
  test('client sends versioned commands and parses status models', () async {
    final transport = FakeTransport([
      {
        'ok': true,
        'status': sampleStatus()['status'],
      },
      {
        'ok': true,
        'status': (sampleStatus()['status'] as Map<String, Object?>)
          ..['phase'] = 'staged',
      },
    ]);
    final client = BigosUpdateClient(transport: transport);
    final status = await client.status();
    expect(transport.requests.first, {'protocol': 1, 'cmd': 'status'});
    expect(status.phase, 'update_available');
    expect(status.currentVersion, '0.2.3-BETA-1.3');
    expect(status.target, 'samsung-starlte');
    expect(status.channelConfigured, isTrue);
    expect(status.available, isNull);
    expect(status.error, isNull);
    expect(status.available?.version, isNull);
    final staged = await client.download();
    expect(transport.requests.last, {'protocol': 1, 'cmd': 'download'});
    expect(staged.phase, 'staged');
    expect(transport.timeouts.last, const Duration(minutes: 30));
  });

  test('parses release artifacts, notes and staged summary', () async {
    final available = {
      'schema': 1,
      'target': 'samsung-starlte',
      'channel': 'stable',
      'version': '0.2.4',
      'min_version': '0.2.0',
      'notes': 'Signed package update',
      'created_at': '2026-12-25T10:00:00Z',
      'reboot_required': true,
      'artifacts': [
        {
          'kind': 'package',
          'name': 'bigos-updates',
          'url': 'artifacts/bigos-updates-0.2.4-1-aarch64.pkg.tar.zst',
          'sha256': 'a' * 64,
          'size': 4096,
          'filename': 'bigos-updates-0.2.4-1-aarch64.pkg.tar.zst',
        },
      ],
    };
    final transport = FakeTransport([
      {
        'ok': true,
        'status': sampleStatus(
          available: available,
          staged: {
            'version': '0.2.4',
            'artifacts': [
              {'name': 'bigos-updates', 'size': 4096},
            ],
          },
        )['status'],
      },
    ]);
    final status = await BigosUpdateClient(transport: transport).check();
    expect(status.available!.version, '0.2.4');
    expect(status.available!.notes, 'Signed package update');
    expect(status.available!.rebootRequired, isTrue);
    expect(status.available!.artifacts.single.kind, 'package');
    expect(status.available!.totalBytes, 4096);
    expect(status.staged!.version, '0.2.4');
    expect(status.staged!.artifactCount, 1);
    expect(status.stagedReady, isFalse);
    expect(status.updateAvailable, isTrue);
  });

  test('daemon error status is returned as status; missing status throws', () async {
    final transport = FakeTransport([
      {
        'ok': false,
        'error': 'signature failed',
        'status': sampleStatus(phase: 'error', error: 'signature failed')['status'],
      },
      {'ok': false, 'error': 'denied'},
    ]);
    final client = BigosUpdateClient(transport: transport);
    final status = await client.status();
    expect(status.hasError, isTrue);
    expect(status.error, 'signature failed');
    await expectLater(client.status(), throwsA(isA<BigosUpdateException>()));
  });

  test('hello exposes role and command list', () async {
    final transport = FakeTransport([
      {
        'ok': true,
        'protocol': 1,
        'role': 'app',
        'app_id': 'com.bigos.updates',
        'commands': ['hello', 'status', 'check', 'download', 'apply', 'reboot'],
      },
    ]);
    final hello = await BigosUpdateClient(transport: transport).hello();
    expect(hello['role'], 'app');
    expect((hello['commands'] as List), contains('apply'));
  });
}
