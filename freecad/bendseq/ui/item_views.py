"""Pointer behaviour for the addon's Qt item views."""


def click_only_rows(view, core):
    """Keep passive pointer movement out of item selection and painting.

    A FreeCAD theme can re-enable mouse tracking when styling the widget.
    Filter only the viewport, leaving editors, tooltips, clicks, wheel and
    button-held drag moves to Qt. The filter dies with this viewport.
    """
    class PassiveMotionFilter(core.QObject):
        def eventFilter(self, watched, event):
            kind = event.type()
            if kind in (core.QEvent.HoverMove, core.QEvent.HoverEnter):
                return True
            return kind == core.QEvent.MouseMove and event.buttons() == core.Qt.NoButton

    viewport = view.viewport()
    viewport.setMouseTracking(False)
    view._passive_motion_filter = PassiveMotionFilter(viewport)
    viewport.installEventFilter(view._passive_motion_filter)
    return view
