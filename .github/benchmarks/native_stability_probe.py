"""Offline developer soak test for a fresh FreeCAD Python process.

Use only a disposable profile (HOME/XDG directories) with FreeCAD and Qt on
PYTHONPATH. This exercises native Part/FCStd/Qt PDF and numeric playback, not
interactive Coin3D rendering or Addon Manager installation.
"""
import argparse
import gc
import json
from pathlib import Path
import tempfile
from time import perf_counter
from types import SimpleNamespace as NS

import FreeCAD as App
import Part  # noqa: F401 - native geometry required for the probe
from freecad.bendseq.commands.workspace_runtime import _qt
from freecad.bendseq.commands.process_memory import memory_sample
from freecad.bendseq.core.kinematics2d.press_cycle import (
    CycleExecutionMode,CyclePhase,PressCycleController,
)
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import build_sheet_preview_faces
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.integration.dxf_manual import add_flat_pattern, build_session, read_lines
from freecad.bendseq.ui.bend_information import bend_rows
from freecad.bendseq.ui.bend_instructions_pdf import export_bend_instructions_pdf


def fixture(path):
    outline=[(0,0),(160,0),(160,100),(0,100),(0,0)]
    lines=list(zip(outline,outline[1:]))+[((x,0),(x,100)) for x in (20,45,95,135)]
    text="0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n"
    for (x,y),(u,v) in lines:
        text+=f"0\nLINE\n8\n0\n10\n{x}\n20\n{y}\n11\n{u}\n21\n{v}\n"
    text+="0\nCIRCLE\n8\n0\n10\n70\n20\n50\n40\n5\n0\nENDSEC\n0\nEOF\n"
    path.write_text(text,encoding="ascii")


def one(path, root, core, gui):
    session=build_session(path,read_lines(path),{4:90.,5:-65.,6:45.,7:-90.},1.5,1.,.31)
    native=root/"test.FCStd"
    pdf=root/"test.pdf"
    doc=App.newDocument("StabilityProbe")
    try:
        add_flat_pattern(doc,session)
        doc.recompute()
        doc.saveAs(str(native))
    finally:
        App.closeDocument(doc.Name)
    doc=App.openDocument(str(native))
    try:
        assert len(doc.DXFContours.Shape.Wires)==2 and len(doc.DXFBendLines.Shape.Edges)==4
        ctrl=session.controller
        ctrl.add_prebend("B01",30.)
        ctrl.add_prebend("B02",-30.)
        tooling=ToolingSetup2D()
        cycle=PressCycleController(ctrl,tooling)
        cycle.set_execution_mode(CycleExecutionMode.BEND_ONLY)
        ticks=0
        # Run multiple complete staged timelines per loaded native document.
        for _ in range(3):
            cycle.reset()
            cycle.play_all()
            while cycle.phase!=CyclePhase.COMPLETED:
                cycle.advance_time(.05)
                ticks+=1
                if ticks%5==0:
                    build_sheet_preview_faces(session.fold_state,session.panel_vertices_xy,
                        cycle.active_bend_id,None,
                        machine_placement=cycle.current_workpiece_placement_3d(),
                        panel_meshes=getattr(session.unfold_data,"panel_meshes",None))
                if ticks>20000:
                    raise RuntimeError("Playback did not complete")
            assert all(abs(session.fold_state.angles[k]-b.angle_deg)<1e-8
                       for k,b in session.fold_state.bends.items())
        cycle.reset()
        workspace=NS(session=session,tooling_setup=tooling,backgauge_model=None,
                     _manual_sequence_prefix=(),_bound_smbs_document=lambda:doc,
                     _effective_operation_orientation_map=dict,
                     _rear_frame_for_preview=lambda i:None,_backgauge_preview_position=lambda i:None)
        export_bend_instructions_pdf(workspace,str(pdf),core,gui,bend_rows(workspace))
        assert pdf.read_bytes().startswith(b"%PDF")
        assert not any(session.fold_state.angles.values())
        return ticks
    finally:
        App.closeDocument(doc.Name)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles",type=int,default=30)
    args=parser.parse_args()
    if args.cycles<1: parser.error("cycles must be positive")
    core,gui,widgets=_qt()
    app=widgets.QApplication.instance() or widgets.QApplication([])
    started=perf_counter()
    reports=[]
    baseline_documents=set(App.listDocuments())
    with tempfile.TemporaryDirectory(prefix="bendseq-soak-") as directory:
        root=Path(directory)
        # Imported FreeCAD modules may not initialize the transient path.
        # Use the isolated temporary directory for this standalone probe.
        App.ConfigSet("TempPath",directory)
        App.ParamGet("User parameter:BaseApp/Preferences/General").SetString("TempPath",directory)
        path=root/"probe.dxf"
        fixture(path)
        ticks=0
        for i in range(1,args.cycles+1):
            ticks+=one(path,root,core,gui)
            app.processEvents()
            core.QCoreApplication.sendPostedEvents(None,core.QEvent.DeferredDelete)
            gc.collect()
            assert set(App.listDocuments())==baseline_documents
            if i in (1,5,args.cycles) or i%10==0:
                reports.append(dict(cycle=i,**memory_sample()))
    print(json.dumps(dict(freecad=list(App.Version()),cycles=args.cycles,ticks=ticks,
                         seconds=round(perf_counter()-started,3),memory=reports),indent=2))


if __name__=="__main__":
    main()
