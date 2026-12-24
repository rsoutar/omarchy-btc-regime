import QtQuick
import Quickshell.Hyprland
import "Link.js" as Link

// What `omarchy-shell shell summon|hide|toggle omarchy-btc-regime` talks to.
// It draws nothing itself: it opens the dropdown under the pill on the focused
// monitor, so a hotkey and a click show the same panel in the same place.
Item {
  id: root

  property bool opened: false

  function open(payloadJson) {
    var monitor = Hyprland.focusedMonitor
    var widget = Link.pick(monitor ? monitor.name : "")
    if (widget) widget.open()
    else console.warn("omarchy-btc-regime: put the widget on the bar to open its panel")
  }

  function close() {
    Link.widgets.forEach(function(widget) { widget.close() })
  }

  Component.onCompleted: {
    Link.summoner = root
    Link.sync()
  }
  Component.onDestruction: if (Link.summoner === root) Link.summoner = null
}
