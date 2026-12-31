"""Visual diagnostics on the existing Coin scene. No CAD document objects."""
from ..commands.machine_backend import backend
from time import monotonic
from .operation_editor import label
from .localization import tr
from ..commands.transfer_review import endpoint, cycle_gaps


def _xyz(point):
    x,y,z = point
    return -y,x,z


def camera(view):
    cam = view._native_view.getCameraNode() if view._native else view._camera
    scale = "height" if hasattr(cam,"height") else "heightAngle"
    return cam,scale


def bookmark(view):
    return view._camera_signature()


def restore(view, values):
    cam,scale = camera(view)
    cam.position.setValue(*values[:3])
    cam.orientation.setValue(*values[3:7])
    cam.focalDistance.setValue(values[7])
    getattr(cam,scale).setValue(values[8])


def solid(view, root, shape, color, transparency):
    coin = view._coin
    points,triangles = shape.tessellate(.12)
    if not triangles:
        return
    scene = coin.SoSeparator()
    material = coin.SoMaterial()
    material.diffuseColor.setValue(*color)
    material.transparency.setValue(transparency)
    scene.addChild(material)
    coords = coin.SoCoordinate3()
    coords.point.setValues(0,len(points),[_xyz(v) for v in points])
    scene.addChild(coords)
    mesh = coin.SoIndexedFaceSet()
    indices = [v for tri in triangles for v in (*tri,-1)]
    mesh.coordIndex.setValues(0,len(indices),indices)
    scene.addChild(mesh)
    root.addChild(scene)


def focus(view, row):
    coin = view._coin
    root = view._review
    root.removeAllChildren()
    solid(view,root,row.sheet,(.15,.62,.86),.52)
    solid(view,root,row.tool,(.68,.7,.74),.65)
    radius = max(15.,row.gap*2.)
    if row.common is not None:
        solid(view,root,row.common,(1.,.04,.02),0.)
        center = _xyz(row.common.BoundBox.Center)
        radius = max(radius,row.common.BoundBox.DiagonalLength)
    else:
        a,b = map(_xyz,row.points)
        center = tuple((u+v)*.5 for u,v in zip(a,b))
        pen = coin.SoBaseColor()
        pen.rgb.setValue(1.,.22,.04)
        root.addChild(pen)
        style = coin.SoDrawStyle()
        style.lineWidth.setValue(3.)
        root.addChild(style)
        coords = coin.SoCoordinate3()
        coords.point.setValues(0,2,[a,b])
        root.addChild(coords)
        line = coin.SoLineSet()
        line.numVertices.set1Value(0,2)
        root.addChild(line)
        position = coin.SoTranslation()
        position.translation.setValue(*center)
        root.addChild(position)
        caption = coin.SoText2()
        caption.string.setValue(f"{row.gap:.3f} mm")
        root.addChild(caption)
    view._normal.whichChild.setValue(coin.SO_SWITCH_NONE)
    cam,scale = camera(view)
    distance = radius*3.5
    normal = cam.orientation.getValue().multVec(coin.SbVec3f(0,0,1)).getValue()
    cam.position.setValue(*(v+distance*n for v,n in zip(center,normal)))
    cam.focalDistance.setValue(distance)
    if scale=="height":
        cam.height.setValue(radius*2.5)


def inspect(p, index, C, W, transfer=True):
    steps = p.session.controller.operation_steps
    if not backend(p).mode and not p._current_mesh_evidence(content=True):
        raise ValueError(tr("run_mesh_again_for_the_current_part_and_tooling"))
    title = label("Sampled transfer" if transfer else "Cycle clearances")
    if transfer:
        from .mesh_preferences import trajectory_settings
        lift,ok = W.QInputDialog.getDouble(p,title,
            label("Vertical lift before withdrawal, mm"),trajectory_settings()[1],0.,500.,2)
        if not ok:
            return
    view = p._preview_3d
    progress = W.QProgressDialog(title,tr("cancel"),0,0,p)
    progress.setWindowModality(C.Qt.WindowModal)
    progress.show()
    last = 0.
    def pulse():
        nonlocal last
        if monotonic()-last>.04:
            W.QApplication.processEvents()
            last = monotonic()
        if p._closing or progress.wasCanceled():
            raise InterruptedError(tr("cancel"))
    p._set_task_busy(True)
    try:
        if transfer:
            start = endpoint(p,index,True)
            end = endpoint(p,index+1,False) if index+1<len(steps) else None
            from ..commands.transfer_review import Passage, traverse
            passage = Passage()
            for _ in traverse(start,end,lift,passage):
                pulse()
            count,rows = passage.count,passage.rows
            if passage.unresolved:
                title += " · "+label("Open intervals")+" · "+str(passage.unresolved)
        else:
            count,rows = cycle_gaps(p,index,pulse)
        from ..commands.collision_identity import verify_source
        verify_source(p)
    finally:
        progress.close()
        progress.deleteLater()
        p._set_task_busy(False)
    show_results(p,steps[index].operation_id,view,W,title,count,rows)


def show_results(p,key,view,W,title,count,rows):
    dlg = W.QDialog(p)
    dlg.setWindowTitle(key+" · "+title)
    layout = W.QVBoxLayout(dlg)
    info = W.QLabel(str(count)+" · "+label("Samples only. Contact includes support. Unmodelled obstacles excluded."))
    info.setWordWrap(True)
    layout.addWidget(info)
    tree = W.QTreeWidget()
    tree.setHeaderLabels([label("Phase"),"%","°",label("Sheet"),label("Obstacle"),"mm","mm³"])
    layout.addWidget(tree)
    for row in rows:
        result = label("Intersection") if row.common is not None else f"{row.gap:.3f}"
        tree.addTopLevelItem(W.QTreeWidgetItem([label(row.phase),str(round(row.fraction*100)),
                                               "" if row.angle is None else f"{row.angle:+.3f}",
                                               row.panel,label(row.obstacle),result,
                                               f"{row.common.Volume:.5g}" if row.common is not None else ""]))
    for i in range(7):
        tree.resizeColumnToContents(i)
    dlg.resize(720,370)
    if view._native and not view._native_view:
        dlg.deleteLater()
        raise ValueError(tr("coin3d_unavailable_check_pivy_coin_in_freecad_python"))
    saved = bookmark(view)
    clipped = view._section.on.getValue()
    view._section.on.setValue(False)
    def show(item,col):
        try:
            focus(view,rows[tree.indexOfTopLevelItem(item)])
        except (RuntimeError,ValueError,TypeError,AttributeError) as exc:
            info.setText(str(exc))
    tree.itemClicked.connect(show)
    first = next((i for i,row in enumerate(rows) if row.common is not None),None)
    if first is not None:
        tree.setCurrentItem(tree.topLevelItem(first))
        show(tree.currentItem(),0)
    try:
        (getattr(dlg,"exec",None) or dlg.exec_)()
    finally:
        view._normal.whichChild.setValue(view._coin.SO_SWITCH_ALL)
        view._section.on.setValue(clipped)
        view._review.removeAllChildren()
        if saved:
            restore(view,saved)
        dlg.deleteLater()


def add_actions(p, entry, C, W, key):
    view = p._preview_3d
    if not getattr(view,"_available",False) or not hasattr(view,"_section"):
        return
    steps = p.session.controller.operation_steps
    index = next(i for i,s in enumerate(steps) if s.operation_id==key)
    def clip():
        node = view._section
        if node.on.getValue():
            node.on.setValue(False)
            return
        x,ok = W.QInputDialog.getDouble(p,label("Section"),"Xₘ, mm",0.,-100000.,100000.,2)
        if ok:
            coin = view._coin
            node.plane.setValue(coin.SbPlane(coin.SbVec3f(0,1,0),x))
            node.on.setValue(True)
    def ghost():
        if view._ghost.getNumChildren():
            view._ghost.removeAllChildren()
            return
        frame = endpoint(p,index-1,True)
        for _,shape in frame.sheet:
            solid(view,view._ghost,shape,(.28,.6,.92),.78)
    def opacity():
        alpha,ok = W.QInputDialog.getInt(p,tr("tooling"),label("Tool transparency, %"),
                                       getattr(p,"_preview_tool_alpha",0),0,95,5)
        if ok:
            p._preview_tool_alpha = alpha
            p._update_3d_preview(force=True)
    entry(label("Tool transparency, %"),opacity)
    result = saved_path(p,key)
    if result and result.witnesses:
        entry(label("Path results"),lambda:inspect_saved(p,key,W))
    entry(label("Cycle clearances"),lambda:inspect(p,index,C,W,False))
    entry(label("Sampled transfer"),lambda:inspect(p,index,C,W))
    entry(label("Section")+" · Xₘ",clip)
    entry(label("Previous operation overlay"),ghost,index>0 or view._ghost.getNumChildren())
    entry(label("Save camera"),lambda:setattr(view,"_user_camera",bookmark(view)))
    entry(label("Restore camera"),lambda:restore(view,view._user_camera),getattr(view,"_user_camera",None))
    def dimensions():
        p._line_dimensions = not getattr(p,"_line_dimensions",False)
        p._flat_render_cache = None
        p._draw_flat_pattern(reset_camera=False)
    entry(label("Flat bend spacing"),dimensions)


def saved_path(p,key):
    mode = backend(p).mode
    if mode:
        return getattr(mode.reports.get(key),"trajectory",None)
    return getattr(p,"_path_results",{}).get(key)


def inspect_saved(p,key,W):
    from ..commands.collision_identity import verify_source
    result = saved_path(p,key)
    if not result or not result.witnesses:
        return
    verify_source(p)
    if not backend(p).mode and not p._current_mesh_evidence(content=True):
        raise ValueError(tr("run_mesh_again_for_the_current_part_and_tooling"))
    show_results(p,key,p._preview_3d,W,result.summary(),result.samples,list(result.witnesses.values()))


def show_path_hits(p,W,paths):
    if not paths:
        return
    from dataclasses import replace
    rows = [replace(row,phase=op+" · "+label(row.phase)) for op,path in paths.items()
            for row in path.witnesses.values() if row.common is not None]
    if rows:
        show_results(p,label("Path results"),p._preview_3d,W,tr("collision_check"),
                     sum(path.samples for path in paths.values()),rows)
