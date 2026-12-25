// SPDX-License-Identifier: GPL-3.0-or-later
library bigos_update;

import 'dart:async';
import 'dart:convert';
import 'dart:ffi';
import 'dart:io';
import 'dart:isolate';

import 'package:ffi/ffi.dart';

const int kBigosUpdateProtocol = 1;
const String kBigosUpdaterSocket = '/run/bigos-updates/updates.sock';

class BigosUpdateException implements Exception {
  BigosUpdateException(this.message);
  final String message;

  @override
  String toString() => 'BigosUpdateException: $message';
}

/// Pluggable transport so widgets and unit tests can run without the native
/// library; the default implementation is [FfiUpdateTransport].
abstract class UpdateTransport {
  Future<Map<String, Object?>> request(
    Map<String, Object?> request, {
    Duration timeout = const Duration(seconds: 20),
  });
}

final class _NativeBindings {
  _NativeBindings(DynamicLibrary lib)
      : abiVersion = lib.lookupFunction<Int32 Function(), int Function()>(
          'bigos_update_abi_version',
        ),
        request =
            lib.lookupFunction<
              Pointer<Utf8> Function(Pointer<Utf8>, Pointer<Utf8>, Int32),
              Pointer<Utf8> Function(Pointer<Utf8>, Pointer<Utf8>, int)
            >('bigos_update_request'),
        free =
            lib.lookupFunction<
              Void Function(Pointer<Utf8>),
              void Function(Pointer<Utf8>)
            >('bigos_update_string_free');

  final int Function() abiVersion;
  final Pointer<Utf8> Function(Pointer<Utf8>, Pointer<Utf8>, int) request;
  final void Function(Pointer<Utf8>) free;

  static DynamicLibrary _openLibrary() {
    final override = Platform.environment['BIGOS_UPDATE_LIB'];
    if (override != null && override.isNotEmpty) {
      return DynamicLibrary.open(override);
    }
    if (Platform.isLinux) return DynamicLibrary.open('libbigos_update.so');
    if (Platform.isMacOS) return DynamicLibrary.open('libbigos_update.dylib');
    if (Platform.isWindows) return DynamicLibrary.open('bigos_update.dll');
    throw BigosUpdateException(
      'bigos_update native shim is unsupported on ${Platform.operatingSystem}',
    );
  }

  static _NativeBindings open() {
    final bindings = _NativeBindings(_openLibrary());
    final abi = bindings.abiVersion();
    if (abi != 1) {
      throw BigosUpdateException(
        'bigos_update native ABI mismatch: library $abi, expected 1',
      );
    }
    return bindings;
  }
}

/// Synchronous FFI round-trip. Call from a worker isolate, not the UI isolate.
String invokeBigosUpdateSync(
  String socketPath,
  String requestJson, {
  int timeoutMs = 20000,
}) {
  final bindings = _NativeBindings.open();
  final path = socketPath.toNativeUtf8();
  final request = requestJson.toNativeUtf8();
  try {
    final result = bindings.request(path, request, timeoutMs);
    if (result == nullptr) {
      throw BigosUpdateException('native updater shim returned NULL');
    }
    try {
      return result.toDartString();
    } finally {
      bindings.free(result);
    }
  } finally {
    malloc.free(path);
    malloc.free(request);
  }
}

/// Default FFI transport; each request runs on a short-lived isolate so a
/// slow daemon call cannot block Flutter's UI isolate.
class FfiUpdateTransport implements UpdateTransport {
  const FfiUpdateTransport({this.socketPath, this.defaultTimeout = const Duration(seconds: 20)});

  final String? socketPath;
  final Duration defaultTimeout;

  String resolveSocketPath() {
    if (socketPath != null && socketPath!.isNotEmpty) return socketPath!;
    final env = Platform.environment['BIGOS_UPDATER_SOCKET'];
    if (env != null && env.isNotEmpty) return env;
    return kBigosUpdaterSocket;
  }

  @override
  Future<Map<String, Object?>> request(
    Map<String, Object?> request, {
    Duration timeout = const Duration(seconds: 20),
  }) async {
    final socket = resolveSocketPath();
    final line = jsonEncode(request);
    final effectiveTimeout = timeout <= Duration.zero ? defaultTimeout : timeout;
    final timeoutMs = effectiveTimeout.inMilliseconds;
    final raw = await Isolate.run(
      () => invokeBigosUpdateSync(socket, line, timeoutMs: timeoutMs),
    );
    final dynamic decoded;
    try {
      decoded = jsonDecode(raw);
    } on FormatException catch (e) {
      throw BigosUpdateException('daemon returned invalid JSON: $e');
    }
    if (decoded is! Map) {
      throw BigosUpdateException('daemon response is not a JSON object');
    }
    return decoded.map((key, value) => MapEntry(key.toString(), value));
  }
}

class UpdateArtifact {
  const UpdateArtifact({
    required this.kind,
    required this.name,
    required this.url,
    required this.sha256,
    required this.size,
    required this.filename,
  });

  final String kind;
  final String name;
  final String url;
  final String sha256;
  final int size;
  final String filename;

  static UpdateArtifact fromJson(Map<String, Object?> json) => UpdateArtifact(
        kind: '${json['kind'] ?? ''}',
        name: '${json['name'] ?? ''}',
        url: '${json['url'] ?? ''}',
        sha256: '${json['sha256'] ?? ''}',
        size: _asInt(json['size']),
        filename: '${json['filename'] ?? json['name'] ?? ''}',
      );
}

class UpdateRelease {
  const UpdateRelease({
    required this.target,
    required this.channel,
    required this.version,
    required this.minVersion,
    required this.notes,
    required this.createdAt,
    required this.rebootRequired,
    required this.artifacts,
  });

  final String target;
  final String channel;
  final String version;
  final String minVersion;
  final String notes;
  final String createdAt;
  final bool rebootRequired;
  final List<UpdateArtifact> artifacts;

  int get totalBytes => artifacts.fold(0, (sum, a) => sum + a.size);

  static UpdateRelease fromJson(Map<String, Object?> json) {
    final rawArtifacts = json['artifacts'];
    return UpdateRelease(
      target: '${json['target'] ?? ''}',
      channel: '${json['channel'] ?? ''}',
      version: '${json['version'] ?? ''}',
      minVersion: '${json['min_version'] ?? ''}',
      notes: '${json['notes'] ?? ''}',
      createdAt: '${json['created_at'] ?? ''}',
      rebootRequired: json['reboot_required'] == true,
      artifacts: rawArtifacts is List
          ? rawArtifacts
                .whereType<Map>()
                .map((e) => UpdateArtifact.fromJson(e.cast<String, Object?>()))
                .toList(growable: false)
          : const [],
    );
  }
}

class UpdateStaged {
  const UpdateStaged({required this.version, required this.artifactCount, required this.totalBytes});

  final String version;
  final int artifactCount;
  final int totalBytes;

  static UpdateStaged? fromJson(Object? value) {
    if (value is! Map) return null;
    final m = value.cast<String, Object?>();
    final artifacts = m['artifacts'];
    var count = 0;
    var bytes = 0;
    if (artifacts is List) {
      count = artifacts.length;
      for (final item in artifacts) {
        if (item is Map) bytes += _asInt(item['size']);
      }
    }
    return UpdateStaged(
      version: '${m['version'] ?? ''}',
      artifactCount: count,
      totalBytes: bytes,
    );
  }
}

class UpdateStatus {
  const UpdateStatus({
    required this.phase,
    required this.currentVersion,
    required this.installedVersion,
    required this.target,
    required this.channel,
    required this.channelUrl,
    required this.channelConfigured,
    required this.available,
    required this.staged,
    required this.progress,
    required this.error,
    required this.message,
    required this.lastChecked,
    required this.busy,
    required this.rebootRequired,
  });

  final String phase;
  final String currentVersion;
  final String? installedVersion;
  final String target;
  final String channel;
  final String channelUrl;
  final bool channelConfigured;
  final UpdateRelease? available;
  final UpdateStaged? staged;
  final double? progress;
  final String? error;
  final String message;
  final String? lastChecked;
  final bool busy;
  final bool rebootRequired;

  bool get isBusy => busy || const {'checking', 'downloading', 'installing', 'rebooting'}.contains(phase);
  bool get updateAvailable => available != null && phase == 'update_available';
  bool get stagedReady => staged != null && phase == 'staged';
  bool get installed => phase == 'installed';
  bool get hasError => phase == 'error' || (error != null && error!.isNotEmpty);
  bool get notConfigured => phase == 'not_configured';

  static UpdateStatus fromJson(Map<String, Object?> json) {
    final rawAvailable = json['available'];
    final rawProgress = json['progress'];
    return UpdateStatus(
      phase: '${json['phase'] ?? 'idle'}',
      currentVersion: '${json['current_version'] ?? ''}',
      installedVersion: _optString(json['installed_version']),
      target: '${json['target'] ?? ''}',
      channel: '${json['channel'] ?? ''}',
      channelUrl: '${json['channel_url'] ?? ''}',
      channelConfigured: json['channel_configured'] == true,
      available: rawAvailable is Map
          ? UpdateRelease.fromJson(rawAvailable.cast<String, Object?>())
          : null,
      staged: UpdateStaged.fromJson(json['staged']),
      progress: rawProgress is num ? rawProgress.toDouble() : null,
      error: _optString(json['error']),
      message: '${json['message'] ?? ''}',
      lastChecked: _optString(json['last_checked']),
      busy: json['busy'] == true,
      rebootRequired: json['reboot_required'] == true,
    );
  }
}

/// Typed client for the bigos-updated JSON-lines socket protocol.
class BigosUpdateClient {
  BigosUpdateClient({UpdateTransport? transport})
      : transport = transport ?? const FfiUpdateTransport();

  final UpdateTransport transport;

  Future<Map<String, Object?>> _request(
    String cmd, {
    Duration timeout = const Duration(seconds: 20),
  }) async {
    return transport.request(
      {'protocol': kBigosUpdateProtocol, 'cmd': cmd},
      timeout: timeout,
    );
  }

  Future<Map<String, Object?>> hello() async {
    final response = await _request('hello');
    if (response['ok'] != true) {
      throw BigosUpdateException('${response['error'] ?? 'hello failed'}');
    }
    return response;
  }

  Future<UpdateStatus> _statusCommand(
    String cmd, {
    Duration timeout = const Duration(seconds: 20),
  }) async {
    final response = await _request(cmd, timeout: timeout);
    final rawStatus = response['status'];
    if (rawStatus is Map) {
      return UpdateStatus.fromJson(rawStatus.cast<String, Object?>());
    }
    final error = response['error'];
    if (response['ok'] != true && error != null) {
      throw BigosUpdateException(error.toString());
    }
    throw BigosUpdateException('daemon response to $cmd had no status');
  }

  Future<UpdateStatus> status() => _statusCommand('status');

  Future<UpdateStatus> check() => _statusCommand('check', timeout: const Duration(seconds: 30));

  Future<UpdateStatus> download() =>
      _statusCommand('download', timeout: const Duration(minutes: 30));

  Future<UpdateStatus> apply() =>
      _statusCommand('apply', timeout: const Duration(minutes: 30));

  Future<UpdateStatus> reboot() =>
      _statusCommand('reboot', timeout: const Duration(seconds: 30));
}

int _asInt(Object? value) {
  if (value is int) return value;
  if (value is num) return value.toInt();
  return int.tryParse('${value ?? ''}') ?? 0;
}

String? _optString(Object? value) {
  if (value == null) return null;
  final s = value.toString();
  return s.isEmpty ? null : s;
}
