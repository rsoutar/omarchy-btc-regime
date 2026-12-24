import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Link.js" as Link
import "Model.js" as Model

// The pill, its dropdown, and the timer that runs fetch.py. All network work
// happens in that process; this only reads the snapshot it leaves behind.
Panel {
  id: root
  moduleName: "omarchy-btc-regime"
  manageIpc: false

  readonly property string cacheDir: (Quickshell.env("XDG_CACHE_HOME") || Quickshell.env("HOME") + "/.cache") + "/omarchy-btc-regime"
  property string statePath: cacheDir + "/state.json"

  property var snapshot: null
  property real nowSeconds: Date.now() / 1000
  property bool fetchFailed: false
  readonly property bool fetching: fetcher.running
  readonly property bool old: Model.old(snapshot, nowSeconds)

  readonly property color green: Model.themeGreen(themeFile.text, "#82be7e")
  function levelColor(level) {
    if (level === "green") return root.green
    if (level === "yellow") return Commons.Color.warning
    if (level === "red") return Commons.Color.urgent
    return Commons.Color.muted
  }

  readonly property string priceText: snapshot && snapshot.price !== null
    ? "$" + Number(snapshot.price).toLocaleString(Qt.locale(Commons.I18n.formatLocale), "f", 0) : "—"
  readonly property string updatedText: {
    if (!snapshot || !snapshot.updatedAt) return catalog.t("updated.never")
    var when = new Date(snapshot.updatedAt * 1000)
    var sameDay = when.toDateString() === new Date(nowSeconds * 1000).toDateString()
    return catalog.t("updated").arg(Qt.locale(Commons.I18n.formatLocale).toString(when, sameDay ? "HH:mm" : "d MMM HH:mm"))
  }

  function screenName() {
    var window = root.QsWindow.window
    return window && window.screen ? window.screen.name : ""
  }

  function load() {
    var next = Model.parse(stateFile.text())
    // Keep the last snapshot on screen when the file is missing or unreadable.
    if (next) snapshot = next
  }

  function refresh() { fetch(true) }

  function fetch(force) {
    if (fetcher.running) return
    var script = decodeURIComponent(String(Qt.resolvedUrl("fetch.py")).replace(/^file:\/\//, ""))
    fetcher.command = ["/usr/bin/python3", "-I", script].concat(force ? ["--force"] : [])
    fetcher.running = true
  }

  function tick() {
    nowSeconds = Date.now() / 1000
    stateFile.reload()
    if (Model.due(snapshot, nowSeconds)) fetch(false)
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: {
    nowSeconds = Date.now() / 1000
    Link.sync()
  }
  Component.onCompleted: {
    Link.addWidget(root)
    load()
    tick()
  }
  Component.onDestruction: Link.removeWidget(root)

  Commons.Translations { id: catalog; directory: Qt.resolvedUrl("i18n") }

  FileView {
    id: stateFile
    path: root.statePath
    watchChanges: true
    blockLoading: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.load()
  }

  Process {
    id: fetcher
    onExited: function(code) {
      root.fetchFailed = code !== 0
      root.nowSeconds = Date.now() / 1000
      stateFile.reload()
    }
  }

  // Checks the wall clock each minute rather than waiting out one long timer,
  // which would stand still while the machine sleeps.
  Timer {
    interval: 60000
    repeat: true
    running: true
    onTriggered: root.tick()
  }

  // Requests carry their own timeouts; this is for a fetcher stuck anyway.
  Timer {
    interval: 150000
    running: fetcher.running
    onTriggered: fetcher.running = false
  }

  Commons.WatchedFile {
    id: themeFile
    path: Commons.Color.currentThemePath + "/colors.toml"
  }

  // A theme switch swaps the whole directory, which the file watch can miss.
  Connections {
    target: Commons.Color
    function onUrgentChanged() { themeSettle.restart() }
    function onBackgroundChanged() { themeSettle.restart() }
    function onAccentChanged() { themeSettle.restart() }
  }
  Timer {
    id: themeSettle
    interval: 250
    onTriggered: themeFile.reread()
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.snapshot && root.snapshot.level !== "unknown"
      ? "₿" + (vertical ? "\n" : " ") + root.snapshot.score + "/" + root.snapshot.total : "₿"
    foreground: root.levelColor(root.snapshot ? root.snapshot.level : "unknown")
    dimmed: root.old
    tooltipText: root.opened ? "" : catalog.t("tooltip").arg(root.priceText).arg(root.snapshot ? root.snapshot.regime : catalog.t("updated.never"))
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.LeftButton) root.toggle()
      else root.refresh()
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      implicitHeight: view.implicitHeight
      anchors.fill: parent
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(key) { if (key === "r") root.refresh() }

      Flickable {
        anchors.fill: parent
        contentWidth: width
        contentHeight: view.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height

        RegimeView {
          id: view
          width: parent.width
          widget: root
          strings: catalog
        }
      }
    }
  }
}
