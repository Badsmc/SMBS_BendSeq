"""Actual Qt sequence view: theme, badge picking and editing controls."""
import unittest
from unittest.mock import Mock, patch


class FlatSequenceUI(unittest.TestCase):
    def qt(self):
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W = _qt()
        except ImportError:
            self.skipTest("Qt host unavailable")
        self.app = W.QApplication.instance() or W.QApplication([])
        return C,G,W

    def test_screen_space_hit_at_different_zooms(self):
        C,G,W = self.qt()
        from freecad.bendseq.ui.workspace_widgets import workspace_widgets
        canvas = workspace_widgets(C,G,W).canvas()
        self.addCleanup(canvas.deleteLater)
        canvas.resize(540,320)
        scene = W.QGraphicsScene(canvas)
        scene.setSceneRect(-10,-10,60,30)
        canvas.setScene(scene)
        canvas.set_bend_targets((("B01", C.QLineF(10,0,10,20)),
                                 ("B02", C.QLineF(12,0,12,20))), True)
        canvas.show()
        self.app.processEvents()
        for scale in (.4, 2., 12.):
            canvas.resetTransform()
            canvas.scale(scale,scale)
            canvas.centerOn(11,10)
            target = canvas.mapFromScene(C.QPointF(12,3))
            transform = canvas.viewportTransform()
            expected=min(("B01","B02"),key=lambda bid: abs(target.x()-transform.map(
                C.QPointF(10 if bid=="B01" else 12,3)).x()))
            self.assertEqual(canvas.bend_at(target),expected)
            if scale >= 2:
                self.assertEqual(expected,"B02")
            far = target + C.QPoint(50,0)
            self.assertIsNone(canvas.bend_at(far))
        canvas.close()

    def test_native_part_sequence_clicks_theme_and_cancel(self):
        try:
            import FreeCAD
        except ImportError:
            self.skipTest("FreeCAD host unavailable")
        C,G,W = self.qt()
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.commands.pressbrake_2d import _PreviewPanel
        from freecad.bendseq.ui.program_window import _make_window
        from freecad.bendseq.ui.flat_pattern import FLAT_LIGHT, FLAT_DARK
        from freecad.bendseq.ui.localization import tr
        original = G.QPalette(self.app.palette())
        old_qss = self.app.styleSheet()
        self.addCleanup(self.app.setPalette,original)
        self.addCleanup(self.app.setStyleSheet,old_qss)
        self.app.setStyleSheet("QWidget {background: white; color: white;}")
        corners = [(0,0),(240,0),(240,100),(0,100),(0,0)]
        hole = [(108,20),(130,20),(130,40),(108,40),(108,20)]
        lines = list(zip(corners,corners[1:])) + [((x,0),(x,100)) for x in (20,45,90,150,195,220)] + list(zip(hole,hole[1:]))
        angles = dict(zip(range(4,10),(90,-90,120,-60,90,-90)))
        session = build_session("Example",lines,angles,1.5,1.5,.4)
        viewer = W.QWidget()
        viewer._available,viewer._native=True,False
        viewer.clear_preview=Mock()
        viewer.release=Mock()
        with patch("freecad.bendseq.ui.coin3d_viewer.create_coin_viewer",return_value=viewer):
            panel = _PreviewPanel()
        self.addCleanup(panel.deleteLater)
        panel.session=session
        original_order=tuple(session.bend_order)
        panel._viewer_tabs.setCurrentWidget(panel._flat_view)
        panel._start_sequence_selection()
        window=_make_window(panel,C,W)
        self.addCleanup(window.deleteLater)
        window.attach()
        window.resize(1080,620)
        self.app.processEvents()
        view=panel._flat_view
        view.reset_camera()
        self.app.processEvents()
        cached=panel._flat_render_cache[1]
        transform=view.transform()
        original_rect=view.scene().sceneRect()
        self.assertTrue(panel._manual_selection_enabled)
        def click(point):
            for event_type in (C.QEvent.MouseButtonPress,C.QEvent.MouseButtonRelease):
                self.app.sendEvent(view.viewport(),G.QMouseEvent(event_type,C.QPointF(point),
                    C.Qt.LeftButton,C.Qt.LeftButton,C.Qt.NoModifier))
        targets=[]
        for i in (3,0,5):
            conn=session.panel_build.connections[i]
            targets.append(conn.bend_id)
            (x1,y1),(x2,y2)=conn.axis_xy
            point=view.mapFromScene(C.QPointF((x1+x2)/2,-(y1+y2)/2))
            self.assertEqual(view.bend_at(point),conn.bend_id)
            click(point)
        self.assertEqual(panel._manual_sequence_prefix,targets)
        self.assertIs(panel._flat_render_cache[1],cached)
        self.assertEqual(view.transform(),transform)
        self.assertEqual(view.scene().sceneRect(),original_rect)
        for dark,colors in ((False,FLAT_LIGHT),(True,FLAT_DARK)):
            pal=G.QPalette(original)
            pal.setColor(G.QPalette.Window,G.QColor("#202124" if dark else "#ffffff"))
            self.app.setPalette(pal)
            self.app.processEvents()
            self.assertEqual(view.scene().backgroundBrush().color(),G.QColor(colors["canvas"]))
            self.assertEqual(view.viewport().grab().toImage().pixelColor(5,5),G.QColor(colors["canvas"]))
            self.assertIs(panel._flat_render_cache[1],cached)
            self.assertEqual(view.transform(),transform)
            self.assertEqual(panel._manual_sequence_prefix,targets)
        count=panel._sequence_strip.findChild(W.QLabel,"SMBS_SequenceCount")
        self.assertIn("3",count.text())
        self.assertIn("6",count.text())
        panel.manual_undo_btn.click()
        self.assertEqual(panel._manual_sequence_prefix,targets[:2])
        panel.manual_clear_btn.click()
        self.assertFalse(panel._manual_sequence_prefix)
        cancel=next(b for b in panel._sequence_strip.findChildren(W.QAbstractButton)
                    if b.accessibleName()==tr("cancel_editing"))
        cancel.click()
        self.assertFalse(panel._manual_selection_enabled)
        self.assertEqual(tuple(session.bend_order),original_order)
        window.close()
        panel.close()
        self.app.processEvents()

    def test_auto_and_mesh_start_from_same_real_sequence_without_reselecting(self):
        try:
            import FreeCAD
        except ImportError:
            self.skipTest("FreeCAD host unavailable")
        C,G,W = self.qt()
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.commands.pressbrake_2d import _PreviewPanel
        from freecad.bendseq.commands import workspace_commands, auto_tooling
        from freecad.bendseq.commands.operation_scope import selected_operations
        corners=[(0,0),(120,0),(120,50),(0,50),(0,0)]
        lines=list(zip(corners,corners[1:]))+[((x,0),(x,50)) for x in (20,60,100)]
        session=build_session("Example",lines,{4:90,5:-90,6:60},1.5,1.5,.4)
        viewer=W.QWidget()
        viewer._available,viewer._native=True,False
        viewer.clear_preview=Mock()
        viewer.release=Mock()
        with patch("freecad.bendseq.ui.coin3d_viewer.create_coin_viewer",return_value=viewer):
            panel=_PreviewPanel()
        self.addCleanup(panel.deleteLater)
        panel.session=session
        panel._viewer_tabs.setCurrentWidget(panel._flat_view)
        panel._start_sequence_selection()
        # This is the actual manual order callback used when clicking the
        # lines, not a second synthetic plan or manually assigned prefix.
        selected=[session.canonical_order[-1],session.canonical_order[0]]
        for bend_id in selected:
            panel._select_flat_bend(bend_id)
        self.assertTrue(panel._manual_selection_enabled)
        panel._native_task_panel=Mock()
        def start_scope(command):
            with patch.object(workspace_commands,"_loaded_workspace",return_value=panel), \
                 patch("freecad.bendseq.commands.collision_identity.verify_source"), \
                 patch("freecad.bendseq.commands.screen_job.start_screen_job") as start:
                command.Activated()
                start.assert_called_once()
                return start.call_args.args[4], start.call_args.args[5]
        try:
            total, factory=start_scope(workspace_commands.AutoToolingCommand())
            self.assertFalse(panel._manual_selection_enabled)
            self.assertEqual(total,2)
            with patch.object(auto_tooling,"_run_selection") as search:
                factory(Mock())
                self.assertEqual([s.bend_id for s in search.call_args.args[4]],selected)
            total, factory=start_scope(workspace_commands.MeshCheckCommand())
            self.assertEqual(total,2)
            self.assertEqual(factory,panel._mesh_check_steps)
            self.assertEqual([s.bend_id for s in selected_operations(session,panel._manual_sequence_prefix)],selected)
            self.assertEqual(panel._manual_sequence_prefix,selected)
            self.assertEqual(list(session.bend_order[:2]),selected)
            # Restore/reordering can legitimately clear the explicit prefix
            # while leaving an authoritative full controller order.
            panel._manual_sequence_prefix=[]
            total, factory=start_scope(workspace_commands.AutoToolingCommand())
            self.assertEqual(total,3)
            with patch.object(auto_tooling,"_run_selection") as search:
                factory(Mock())
                self.assertEqual(tuple(s.bend_id for s in search.call_args.args[4]),tuple(session.bend_order))
        finally:
            panel._native_task_panel=None
            panel.close()

if __name__=="__main__":
    unittest.main()
