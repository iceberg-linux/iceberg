import QtQuick 2.0
import calamares.slideshow 1.0

Presentation {
    id: presentation

    Slide {
        Image {
            source: "welcome.png"
            anchors.centerIn: parent
            width: 240
            height: 240
            fillMode: Image.PreserveAspectFit
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 36
            width: parent.width - 80
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            text: "Installing Iceberg Linux. The new system is written as an atomic deployment, so a failed update can always be rolled back."
            color: "#2b7fb8"
            font.pixelSize: 15
        }
    }

    Slide {
        Text {
            anchors.centerIn: parent
            width: parent.width - 100
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            text: "Your desktop choice is installed as a complete, self-contained image. GNOME, KDE Plasma and LXQt never share packages, so they cannot conflict."
            color: "#2b7fb8"
            font.pixelSize: 18
        }
    }
}
