// SPDX-License-Identifier: GPL-3.0-or-later
//
// bigOS Player UI.  Uses the official Flutter Linux GTK embedder; the UI has
// no audio capability and holds no playback state that must survive teardown.
// Audio lives in a separate UID worker; the UI talks to bigos-mediad over a
// private UNIX socket (JSON lines).
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';

const String kMediadSocket = '/run/bigos/mediad.sock';

Future<Map<String, dynamic>> mediadCall(Map<String, dynamic> request) async {
  final socket = await Socket.connect(
    InternetAddress(kMediadSocket, type: InternetAddressType.unix),
    0,
  );
  try {
    socket.write('${jsonEncode(request)}\n');
    await socket.flush();
    final line = await socket
        .cast<List<int>>()
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .first;
    return jsonDecode(line) as Map<String, dynamic>;
  } finally {
    await socket.close();
  }
}

void main() {
  runApp(const BigosPlayerApp());
}

class BigosPlayerApp extends StatelessWidget {
  const BigosPlayerApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'bigOS Player',
      debugShowCheckedModeBanner: false,
      theme: ThemeData.dark(useMaterial3: true),
      home: const PlayerPage(),
    );
  }
}

class PlayerPage extends StatefulWidget {
  const PlayerPage({super.key});

  @override
  State<PlayerPage> createState() => _PlayerPageState();
}

class _PlayerPageState extends State<PlayerPage> {
  String _status = 'stopped';
  String _title = '';

  Future<void> _send(String cmd, [Object? arg]) async {
    try {
      await mediadCall({'cmd': cmd, if (arg != null) 'arg': arg});
      final snap = await mediadCall({'cmd': 'snapshot'});
      setState(() {
        _status = (snap['metadata']?['status'] ?? snap['playback_status'] ?? 'stopped').toString();
        _title = (snap['metadata']?['xesam:title'] ?? '').toString();
      });
    } catch (error) {
      setState(() => _status = 'broker unavailable: $error');
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('bigOS Player')),
      body: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(_title.isEmpty ? 'Nothing playing' : _title,
                style: Theme.of(context).textTheme.titleLarge),
            const SizedBox(height: 8),
            Text(_status),
            const SizedBox(height: 24),
            Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                IconButton(
                  iconSize: 48,
                  icon: const Icon(Icons.skip_previous),
                  onPressed: () => _send('Previous'),
                ),
                IconButton(
                  iconSize: 64,
                  icon: const Icon(Icons.play_pause),
                  onPressed: () => _send('PlayPause'),
                ),
                IconButton(
                  iconSize: 48,
                  icon: const Icon(Icons.skip_next),
                  onPressed: () => _send('Next'),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
