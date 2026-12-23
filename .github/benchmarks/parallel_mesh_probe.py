"""Reproducible CPU-heavy numeric mesh comparison (not an end-to-end CAD timing)."""
import json
from statistics import median
from time import perf_counter
from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d.parallel_mesh import NumericMeshPool


def fixture(side=32):
    points = tuple((float(i), float(j), 0.) for i in range(side+1) for j in range(side+1))
    facets = tuple(f for i in range(side) for j in range(side) for a in (i*(side+1)+j,)
                   for f in ((a,a+1,a+side+1),(a+1,a+side+2,a+side+1)))
    bounds = mesh._bounds(points)
    parts = tuple(mesh._SheetPart(str(k),points,facets,bounds) for k in range(4))
    data = mesh._SheetSample(parts,tuple((p.component,p.bounds) for p in parts),
                            4*len(facets),4*len(points))
    n = side//2+1
    vertices = tuple((float(i)*2,float(j)*2,0.) for i in range(n) for j in range(n))
    tris = [(vertices[a],vertices[a+1],vertices[a+n]) for i in range(n-1) for j in range(n-1) for a in (i*n+j,)]
    tree = mesh._tree([(mesh._bounds(t),t) for t in tris],lambda:None)
    return data, (("punch",tree),("die",tree))


def main():
    data, trees = fixture()
    def scan(stop):
        return mesh._crossing_pairs(data,trees,(),0.,perf_counter()+30,stop,indexed=True)
    def timed(pool=None):
        start = perf_counter()
        found = pool.run(scan,lambda:False) if pool else scan(lambda:False)
        return perf_counter()-start, found
    serial = [timed() for _ in range(3)]
    pool = NumericMeshPool()
    try:
        concurrent = [timed(pool) for _ in range(4)]
        assert all(found == serial[0][1] for _,found in concurrent)
        assert all(found == serial[0][1] for _,found in serial)
        print(json.dumps({"sheet_triangles":len(data), "tool_triangles":256,
                          "serial_median_ms":median(t for t,_ in serial)*1000,
                          "first_parallel_ms":concurrent[0][0]*1000,
                          "warm_parallel_median_ms":median(t for t,_ in concurrent[1:])*1000,
                          "parallel_scans":pool.parallel_scans,"fallbacks":pool.serial_fallbacks,
                          "distinct_cpu_workers":len(pool.worker_pids),"results_equal":True}, indent=2))
    finally:
        pool.close()


if __name__ == "__main__":
    main()
