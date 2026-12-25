import 'dart:io';

import 'package:bigos_update/bigos_update.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final socket = Platform.environment['BIGOS_UPDATE_TEST_SOCKET'];
  final lib = Platform.environment['BIGOS_UPDATE_LIB'];

  test(
    'native FFI transport decodes a real daemon response',
    () async {
      final transport = FfiUpdateTransport(socketPath: socket);
      final response = await transport.request({'protocol': 1, 'cmd': 'hello'});
      expect(response['ok'], isTrue);
      expect(response['role'], 'app');
    },
    skip: (socket == null || lib == null)
        ? 'set BIGOS_UPDATE_TEST_SOCKET and BIGOS_UPDATE_LIB to run the native smoke test'
        : false,
  );
}
