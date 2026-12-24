.pragma library

// Joins the plugin's two entry points. The shell loads the panel entry point
// apart from the bar, so summon, hide and toggle reach SummonPanel.qml, while
// the dropdown lives in the bar widget it hangs from (one per monitor).
var widgets = []
var summoner = null

function addWidget(widget) {
  if (widgets.indexOf(widget) === -1) widgets.push(widget)
}

function removeWidget(widget) {
  widgets = widgets.filter(function(other) { return other !== widget })
  sync()
}

function sync() {
  if (summoner) summoner.opened = widgets.some(function(widget) { return widget.opened })
}

function pick(screenName) {
  for (var i = 0; i < widgets.length; i++)
    if (widgets[i].screenName() === screenName) return widgets[i]
  return widgets.length ? widgets[0] : null
}
