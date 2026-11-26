"""Write the example project files (run once: python examples/make_examples.py)."""
import copy, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from flashgen import Project, Material, Region, Mesh, Output
from flashgen.model import Beam, Element, Pulse

here = os.path.dirname(os.path.abspath(__file__))

AL = Material(name="targ", label="Aluminium", A=26.9815386, Z=13.0, Zmin=0.02, rho=2.7,
              eos_table="al-imx-003.cn4", op_file="al-imx-003.cn4")
HE = Material(name="cham", label="Helium (chamber gas)", A=4.002602, Z=2.0, Zmin=None, rho=1.0e-06,
              eos_table="he-imx-005.cn4", op_file="he-imx-005.cn4")

# 1) exact LaserSlab example (2D cylindrical), lens given manually as in example.par
ls = Project(sim_name="LaserSlabGen", materials=[HE, AL], background="cham",
             regions=[Region(material="targ", shape="rect", xmin=0.0, xmax=200.0e-04,
                             ymin=60.0e-04, ymax=80.0e-04, comment="Al slab")])
ls.laser.beams = [Beam(placement="manual", lens=[1000.0e-04, 0.0, -1000.0e-04],
                       target=[0.0, 0.0, 60.0e-04])]
ls.save(os.path.join(here, "laserslab.yaml"))

# 2) multilayer target: CH ablator on Al on CH, beam given by target + angle, FWHM spot
CH = Material(name="ch", label="Polystyrene (CH), check table name", Zmin=0.02, rho=1.05,
              eos_table="polystyrene-imx-001.cn4", op_file="polystyrene-imx-001.cn4",
              elements=[Element("C", 6, 12.011, 1), Element("H", 1, 1.008, 1)])
CH.update_from_elements()
ml = copy.deepcopy(ls)
ml.sim_name = "LaserMultiLayer"
ml.materials = [HE, CH, AL]
ml.regions = [
    Region(material="ch",   shape="layer", ymin=50.0e-04, ymax=55.0e-04, comment="ablator"),
    Region(material="targ", shape="layer", ymin=55.0e-04, ymax=70.0e-04, comment="Al"),
    Region(material="ch",   shape="layer", ymin=70.0e-04, ymax=75.0e-04, comment="rear side"),
]
ml.laser.beams = [Beam(placement="angle", target_x=0.0, target_y=50.0e-04, angle=30.0,
                       spot_by_fwhm=True, fwhm=15.0e-04)]
ml.output = Output(basenm="multilayer_", log_file="multilayer.log", run_comment="Multilayer target")
ml.save(os.path.join(here, "multilayer.yaml"))

# 3) Al sphere with CH shell in He, 2D cylindrical (r-z): circles centred on the axis.
#    Pulse given as peak intensity.
sp = copy.deepcopy(ml)
sp.sim_name = "LaserSphere"
sp.regions = [
    Region(material="ch",   shape="circle", x0=0.0, y0=40.0e-04, radius=15.0e-04, comment="CH shell"),
    Region(material="targ", shape="circle", x0=0.0, y0=40.0e-04, radius=12.0e-04, comment="Al core"),
]
sp.laser.beams = [Beam(placement="angle", target_x=0.0, target_y=25.0e-04, angle=0.0,
                       spot_by_fwhm=True, fwhm=20.0e-04, lens_semi_axis_major=20.0e-04,
                       target_semi_axis_major=20.0e-04, target_semi_axis_minor=20.0e-04)]
sp.laser.pulses = [Pulse(times=[0.0, 0.1e-09, 1.0e-09, 1.1e-09],
                         powers=[0.0, 1.0e14, 1.0e14, 0.0], mode="intensity")]
sp.output = Output(basenm="sphere_", log_file="sphere.log", run_comment="Sphere target")
sp.save(os.path.join(here, "sphere.yaml"))

# 4) 1D planar multilayer, laser from the left
one = copy.deepcopy(ml)
one.sim_name = "Laser1D"
one.mesh = Mesh(ndim=1, geometry="cartesian", xmin=0.0, xmax=100.0e-04, nxb=16,
                nblockx=4, lrefine_max=4, bc_xl="outflow", bc_xr="outflow")
one.regions = [
    Region(material="ch",   shape="layer", xmin=50.0e-04, xmax=55.0e-04, comment="ablator"),
    Region(material="targ", shape="layer", xmin=55.0e-04, xmax=70.0e-04, comment="Al"),
]
one.physics.rt_bc = ["vacuum", "vacuum"]
one.laser.beams = [Beam(placement="angle", target_x=50.0e-04, angle=0.0, cross_section="uniform",
                        grid_type="regular1D", number_of_rays=1)]
one.output = Output(basenm="laser1d_", log_file="laser1d.log", run_comment="1D multilayer")
one.save(os.path.join(here, "laser1d.yaml"))

# 5) foam layer from the user's example: C5H8O2 at 0.25 g/cc, tables in /tmp/lwegert on the cluster
FOAM = Material(name="targ", label="Polycarbonate foam", rho=0.25, tele=293.0, tion=293.0,
                trad=293.0, Zmin=0.02, eos_table="polycarbonate_7740.cn4",
                op_file="polycarbonate_7740.cn4",
                elements=[Element("C", 6, 12.011, 5), Element("H", 1, 1.008, 8),
                          Element("O", 8, 15.999, 2)])
FOAM.update_from_elements()
fo = copy.deepcopy(ml)
fo.sim_name = "LaserFoam"
fo.materials = [HE, FOAM]
fo.regions = [Region(material="targ", shape="layer", ymin=50.0e-04, ymax=70.0e-04, comment="foam")]
fo.output = Output(basenm="foam_", log_file="foam.log", run_comment="Foam target",
                   cluster_table_dir="/tmp/lwegert")
fo.save(os.path.join(here, "foam.yaml"))
print("ok")
