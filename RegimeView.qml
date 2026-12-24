import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// The dropdown's content: price and regime, one row per signal, feed trouble.
Column {
  id: root

  required property var widget
  required property var strings
  readonly property var snapshot: widget.snapshot
  readonly property color dim: Util.alpha(Commons.Color.popups.text, 0.65)

  spacing: Style.spacing.panelGap

  Item {
    width: parent.width
    height: Math.max(priceRow.height, refreshButton.height)

    Row {
      id: priceRow
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.spacing.lg

      PlainText {
        id: price
        text: root.widget.priceText
        font.pixelSize: Style.font.display
        font.bold: true
        opacity: root.snapshot && root.snapshot.priceStale ? 0.5 : 1
      }
      PlainText {
        anchors.baseline: price.baseline
        visible: !!root.snapshot && root.snapshot.change !== null
        text: {
          if (!visible) return ""
          var change = root.snapshot.change
          return root.strings.t("today").arg((change > 0 ? "+" : change < 0 ? "−" : "") + Commons.I18n.formatNumber(Math.abs(change), 1) + "%")
        }
        color: root.dim
      }
    }

    Button {
      id: refreshButton
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      text: root.strings.t(root.widget.fetching ? "refreshing" : "refresh")
      iconText: "󰑐"
      iconSpinning: root.widget.fetching
      bordered: true
      foreground: Commons.Color.popups.text
      onClicked: root.widget.refresh()
    }
  }

  Item {
    width: parent.width
    height: badge.height

    Rectangle {
      id: badge
      readonly property color tint: root.widget.levelColor(root.snapshot ? root.snapshot.level : "unknown")
      visible: !!root.snapshot
      anchors.left: parent.left
      width: badgeText.implicitWidth + Style.spacing.controlPaddingX * 2
      height: badgeText.implicitHeight + Style.spacing.sm * 2
      radius: Style.cornerRadius
      color: Util.alpha(tint, 0.16)
      border.color: Util.alpha(tint, 0.6)
      border.width: 1

      PlainText {
        id: badgeText
        anchors.centerIn: parent
        text: root.snapshot ? root.snapshot.regime : ""
        color: badge.tint
        font.bold: true
      }
    }
    PlainText {
      anchors.left: badge.right
      anchors.leftMargin: Style.spacing.lg
      anchors.verticalCenter: parent.verticalCenter
      visible: !!root.snapshot
      text: root.snapshot ? root.strings.t("score").arg(root.snapshot.score).arg(root.snapshot.total) : ""
    }
    PlainText {
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      text: root.widget.updatedText
      color: root.dim
      font.pixelSize: Style.font.bodySmall
    }
  }

  PlainText {
    width: parent.width
    visible: text !== ""
    text: {
      var snapshot = root.snapshot
      if (!snapshot) return ""
      var parts = []
      if (snapshot.weekAgo !== null) {
        var direction = snapshot.score > snapshot.weekAgo ? "up" : snapshot.score < snapshot.weekAgo ? "down" : "same"
        var trend = root.strings.t("trend." + direction)
        parts.push(direction === "same" ? trend : trend.arg(snapshot.weekAgo))
      }
      if (snapshot.pending !== "") parts.push(root.strings.t("pending").arg(snapshot.pending))
      return parts.join(" · ")
    }
    color: root.dim
    font.pixelSize: Style.font.bodySmall
    wrapMode: Text.Wrap
  }

  PanelSeparator { foreground: Commons.Color.popups.text }

  PlainText {
    width: parent.width
    visible: !root.snapshot && !root.widget.fetchFailed
    text: root.strings.t("loading")
    color: root.dim
  }

  Repeater {
    model: root.snapshot ? root.snapshot.signals : []

    delegate: Item {
      id: row
      required property var modelData
      width: root.width
      height: lines.height

      Rectangle {
        id: dot
        anchors.left: parent.left
        y: Math.round(title.y + (title.height - height) / 2)
        width: Style.space(9)
        height: width
        radius: width / 2
        color: root.widget.levelColor(row.modelData.status)
      }

      Column {
        id: lines
        anchors.left: dot.right
        anchors.leftMargin: Style.spacing.xl
        anchors.right: parent.right
        spacing: Style.spacing.xxs

        Item {
          id: title
          width: parent.width
          height: Math.max(name.height, value.height)

          PlainText {
            id: name
            anchors.left: parent.left
            anchors.right: value.left
            anchors.rightMargin: Style.spacing.lg
            text: root.strings.t("title." + row.modelData.id) + (row.modelData.stale ? " · " + root.strings.t("stale") : "")
            font.pixelSize: Style.font.subtitle
            font.bold: true
            elide: Text.ElideRight
          }
          PlainText {
            id: value
            anchors.right: parent.right
            text: row.modelData.value
            font.pixelSize: Style.font.subtitle
            font.bold: true
            opacity: row.modelData.stale ? 0.6 : 1
          }
        }
        PlainText {
          width: parent.width
          text: row.modelData.reason
          wrapMode: Text.Wrap
        }
        PlainText {
          width: parent.width
          visible: text !== ""
          text: row.modelData.delta
          color: root.dim
          font.pixelSize: Style.font.bodySmall
          wrapMode: Text.Wrap
        }
      }
    }
  }

  PanelSeparator {
    foreground: Commons.Color.popups.text
    visible: footer.visible
  }

  PlainText {
    id: footer
    width: parent.width
    visible: text !== ""
    text: {
      var lines = root.snapshot ? root.snapshot.notes.slice() : []
      if (root.widget.fetchFailed) lines.unshift(root.strings.t("footer.fetcher"))
      else if (root.widget.old) lines.unshift(root.strings.t("footer.old").arg(new Date(root.snapshot.updatedAt * 1000).toLocaleString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)))
      return lines.join("\n")
    }
    color: Commons.Color.warning
    font.pixelSize: Style.font.bodySmall
    wrapMode: Text.Wrap
  }
}
