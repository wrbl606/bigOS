// SPDX-License-Identifier: GPL-3.0-or-later
// bigOS UI toolkit comparison sample: Qt Quick 6.

#include <QElapsedTimer>
#include <QGuiApplication>
#include <QQmlApplicationEngine>
#include <QQuickWindow>
#include <QSGRendererInterface>
#include <QUrl>
#include <cstdio>

int main(int argc, char* argv[]) {
  // Panfrost on the S9 is well exercised through GLES/OpenGL. Pin the Qt
  // Quick scene graph to OpenGL so the sample does not depend on PanVK.
  QQuickWindow::setGraphicsApi(QSGRendererInterface::OpenGL);
  qputenv("QT_QUICK_CONTROLS_STYLE", QByteArrayLiteral("Basic"));

  QGuiApplication app(argc, argv);
  app.setApplicationName(QStringLiteral("com.bigos.sample.qtquick"));
  app.setOrganizationName(QStringLiteral("bigOS"));
  // Qt Wayland derives xdg_toplevel.app_id from the desktop file name.
  app.setDesktopFileName(QStringLiteral("com.bigos.sample.qtquick"));

  QQmlApplicationEngine engine;
  QObject::connect(
      &engine, &QQmlApplicationEngine::objectCreationFailed, &app,
      []() { QCoreApplication::exit(1); }, Qt::QueuedConnection);
  engine.load(QUrl(QStringLiteral("qrc:/qt/qml/BigosSample/Main.qml")));
  if (engine.rootObjects().isEmpty()) {
    return 1;
  }

  const bool bench = qEnvironmentVariableIsSet("BIGOS_SAMPLE_FPS");
  if (bench) {
    if (auto* window =
            qobject_cast<QQuickWindow*>(engine.rootObjects().constFirst())) {
      auto* frames = new unsigned long long(0);
      auto* clock = new QElapsedTimer();
      clock->start();
      QObject::connect(window, &QQuickWindow::frameSwapped, &app, [frames, clock]() {
        ++*frames;
        const qint64 elapsed = clock->elapsed();
        if (elapsed >= 1000) {
          const double seconds = elapsed / 1000.0;
          std::fprintf(stderr,
                       "sample-fps framework=qtquick frames=%llu seconds=%.2f fps=%.1f\n",
                       *frames, seconds, *frames / seconds);
          *frames = 0;
          clock->restart();
        }
      });
    }
  }

  return app.exec();
}
