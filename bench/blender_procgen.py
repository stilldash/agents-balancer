"""Small procedural generation for benchmarks: a displaced terrain plus scattered rocks, exported as .glb.

    blender -b --factory-startup -P blender_procgen.py -- OUT_DIR [DETAIL] [SEED]
DETAIL controls subdivision (memory/CPU), default 7.
"""
import os
import random
import sys
import time

import bpy

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
out = argv[0] if argv else "."
detail = int(argv[1]) if len(argv) > 1 else 7
seed = int(argv[2]) if len(argv) > 2 else 1
random.seed(seed)
t0 = time.time()
bpy.ops.wm.read_factory_settings(use_empty=True)

bpy.ops.mesh.primitive_grid_add(x_subdivisions=2 ** detail, y_subdivisions=2 ** detail, size=40)
terrain = bpy.context.active_object
tex = bpy.data.textures.new("noise", type="CLOUDS")
tex.noise_scale = 4.0
disp = terrain.modifiers.new("disp", type="DISPLACE")
disp.texture = tex
disp.strength = 3.0
bpy.ops.object.modifier_apply(modifier=disp.name)

for i in range(40 * detail):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=random.uniform(0.2, 1.0),
                                          location=(random.uniform(-18, 18), random.uniform(-18, 18), 2))
    rock = bpy.context.active_object
    rock.scale = (random.uniform(0.6, 1.4), random.uniform(0.6, 1.4), random.uniform(0.4, 1.0))

os.makedirs(out, exist_ok=True)
path = os.path.join(out, f"terrain_d{detail}_s{seed}.glb")
bpy.ops.export_scene.gltf(filepath=path, export_format="GLB")
verts = sum(len(o.data.vertices) for o in bpy.data.objects if o.type == "MESH")
print(f"PROCGEN_OK verts={verts} seconds={time.time() - t0:.1f} file={path}")
