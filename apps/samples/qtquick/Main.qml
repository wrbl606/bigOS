// SPDX-License-Identifier: GPL-3.0-or-later
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window

ApplicationWindow {
    id: root
    visible: true
    width: 360
    height: 740
    color: "#0b0d10"
    title: "Updates — Qt Quick Sample"
    flags: Qt.Window | Qt.FramelessWindowHint

    property int progress: 35
    property real shimmer: 0.0
    property string statusText: "Update available"
    property string detailText: "0.2.3-BETA-1.3 · 48 MB · signed"

    readonly property var notes: [
        "Signed update channels for package and boot artifacts",
        "Offline rollback to the previous root snapshot",
        "Panfrost AFBC repacking stays in the device layer",
        "First-boot PIN provisioning uses the passcode vault",
        "Sandboxed app UIDs get private state directories",
        "Wayland surfaces share the compositor frame clock",
        "Touch scrolling with kinetic deceleration",
        "System fonts and high-DPI scaling",
        "Virtual keyboard and IME integration",
        "Portal-based file chooser access",
        "Accessibility tree bridged to AT-SPI",
        "Low-memory footprint on 4 GB devices"
    ]

    NumberAnimation on shimmer {
        from: 0.0
        to: 1.0
        duration: 1400
        loops: Animation.Infinite
        running: true
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 18
        spacing: 14

        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            Text {
                text: "Updates"
                color: "#f8fafc"
                font.pixelSize: 30
                font.bold: true
                Layout.fillWidth: true
            }

            Rectangle {
                implicitWidth: 96
                implicitHeight: 28
                radius: 14
                color: "#41cd52"
                Text {
                    anchors.centerIn: parent
                    text: "Qt Quick 6"
                    color: "#07110a"
                    font.pixelSize: 12
                    font.bold: true
                }
            }
        }

        Text {
            Layout.fillWidth: true
            text: "bigOS sample · QML + OpenGL scene graph"
            color: "#94a3b8"
            font.pixelSize: 13
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 196
            radius: 18
            color: "#151a21"
            border.color: "#273241"
            border.width: 1

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 16
                spacing: 9

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8

                    Rectangle {
                        width: 9
                        height: 9
                        radius: 4.5
                        color: "#3b82f6"
                    }

                    Text {
                        Layout.fillWidth: true
                        text: root.statusText
                        color: "#f8fafc"
                        font.pixelSize: 18
                        font.bold: true
                    }

                    Text {
                        text: root.progress + "%"
                        color: "#93c5fd"
                        font.pixelSize: 14
                        font.bold: true
                    }
                }

                Text {
                    Layout.fillWidth: true
                    text: root.detailText
                    color: "#94a3b8"
                    font.pixelSize: 13
                }

                Rectangle {
                    Layout.fillWidth: true
                    height: 10
                    radius: 5
                    color: "#1f2937"
                    clip: true

                    Rectangle {
                        height: parent.height
                        width: Math.max(8, parent.width * root.progress / 100.0)
                        radius: 5
                        color: "#3b82f6"
                    }

                    Rectangle {
                        width: 56
                        height: parent.height
                        radius: 5
                        color: "#bfdbfe"
                        opacity: 0.75
                        x: (parent.width - width) * root.shimmer
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8

                    Button {
                        id: checkButton
                        Layout.fillWidth: true
                        implicitHeight: 40
                        text: "Check"
                        onClicked: {
                            root.progress = 0
                            root.statusText = "Up to date"
                            root.detailText = "0.2.3-BETA-1.3 · checked just now"
                        }
                        contentItem: Text {
                            text: checkButton.text
                            color: "#e5edf5"
                            font.pixelSize: 13
                            font.bold: true
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            radius: 10
                            color: checkButton.down ? "#1e3a8a"
                                 : (checkButton.hovered ? "#334155" : "#243040")
                            border.color: "#334155"
                            border.width: 1
                        }
                    }

                    Button {
                        id: downloadButton
                        Layout.fillWidth: true
                        implicitHeight: 40
                        text: "Download"
                        onClicked: {
                            root.progress = 68
                            root.statusText = "Downloading update"
                            root.detailText = "0.2.3-BETA-1.3 · 33 MB / 48 MB"
                        }
                        contentItem: Text {
                            text: downloadButton.text
                            color: "#e5edf5"
                            font.pixelSize: 13
                            font.bold: true
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            radius: 10
                            color: downloadButton.down ? "#1e3a8a"
                                 : (downloadButton.hovered ? "#334155" : "#243040")
                            border.color: "#334155"
                            border.width: 1
                        }
                    }

                    Button {
                        id: installButton
                        Layout.fillWidth: true
                        implicitHeight: 40
                        text: "Install"
                        onClicked: {
                            root.progress = 100
                            root.statusText = "Ready to install"
                            root.detailText = "Restart before boot artifacts change"
                        }
                        contentItem: Text {
                            text: installButton.text
                            color: "#ffffff"
                            font.pixelSize: 13
                            font.bold: true
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            radius: 10
                            color: installButton.down ? "#1d4ed8"
                                 : (installButton.hovered ? "#2563eb" : "#3b82f6")
                            border.color: "#60a5fa"
                            border.width: 1
                        }
                    }
                }
            }
        }

        Text {
            Layout.fillWidth: true
            text: "RELEASE NOTES"
            color: "#64748b"
            font.pixelSize: 11
            font.bold: true
            font.letterSpacing: 1.2
        }

        ListView {
            id: notesList
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 8
            model: root.notes

            delegate: Rectangle {
                width: notesList.width
                height: 54
                radius: 12
                color: "#12171d"
                border.color: "#1f2933"
                border.width: 1

                Text {
                    anchors.fill: parent
                    anchors.leftMargin: 14
                    anchors.rightMargin: 14
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    text: ("0" + (index + 1)).slice(-2) + "  " + modelData
                    color: "#cbd5e1"
                    font.pixelSize: 13
                }
            }

            ScrollBar.vertical: ScrollBar {
                policy: ScrollBar.AsNeeded
            }
        }

        Text {
            Layout.fillWidth: true
            horizontalAlignment: Text.AlignHCenter
            text: "Drag to scroll · Qt Quick sample 0.1.0"
            color: "#475569"
            font.pixelSize: 11
        }
    }
}
