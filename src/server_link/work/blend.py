# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs inside Blender, in a work machine: its part of a render that several computers do together.

  blender -b FILE --disable-autoexec -P blend.py -- STEP '{"…": …}'

  look     what's in the file: frames, size, engine, the files it needs, whether one picture can be split
  prepare  works out physics nobody baked (a computer that starts at frame 100 wouldn't have it)
  frames   renders whole frames
  piece    renders one strip of a picture, before noise removal and compositing
  finish   puts the strips together, then noise removal, compositing and saving, like Blender does

Every line it has to say to node/work.py starts with "SL:" and is JSON. Works in Blender 3.6 and newer."""

import json
import os
import re
import sys
import time
import traceback

import bpy

STEP, ARG = sys.argv[sys.argv.index("--") + 1:][:2]
ARG = json.loads(ARG)
FOLDER = ARG.get("files") or ""    # the machine's copy of the computer the file comes from


def say(**what):
    print("\nSL:" + json.dumps(what), flush=True)


# ------------------------------------------------------------------ files

def windows(path):
    return re.match(r"^[A-Za-z]:[\\/]", path or "") is not None


def windows_paths():
    """C:\\… from a file made on Windows: to where those files are in this machine."""
    for name in ("images", "movieclips", "sounds", "fonts", "volumes", "cache_files", "libraries"):
        for d in getattr(bpy.data, name, []):
            if windows(d.filepath):
                try:
                    d.filepath = FOLDER + "/" + d.filepath[0].upper() + "/" + d.filepath[3:].replace("\\", "/")
                except (AttributeError, RuntimeError):
                    pass


def wanted():
    """Every file and folder outside the .blend that it uses, as it's written there."""
    out = set()
    for p in bpy.utils.blend_paths(absolute=False, packed=False, local=False):
        out.add(p)
    for img in bpy.data.images:
        if img.source in {"SEQUENCE", "TILED"} and img.filepath and not img.packed_file:
            out.add(img.filepath)
    many = [img.filepath for img in bpy.data.images if img.source == "SEQUENCE"]
    many += [c.filepath for c in bpy.data.movieclips if c.source == "SEQUENCE"]
    many += [v.filepath for v in bpy.data.volumes if v.is_sequence]
    many += [c.filepath for c in bpy.data.cache_files if getattr(c, "is_sequence", False)]
    folders = set()
    for ob in bpy.data.objects:
        for m in ob.modifiers:
            if m.type == "FLUID" and m.fluid_type == "DOMAIN":
                folders.add(m.domain_settings.cache_directory)
            if m.type == "NODES" and getattr(m, "bake_directory", ""):
                folders.add(m.bake_directory)
            if m.type == "OCEAN" and m.is_cached:
                folders.add(m.filepath)
    folders.add("//blendcache_" + os.path.splitext(bpy.path.basename(bpy.data.filepath))[0])
    return [{"path": p, "many": p in many} for p in sorted(out - folders) if p] + \
        [{"path": p, "folder": True} for p in sorted(folders) if p]


# ------------------------------------------------------------------ physics

def unbaked():
    """What moves by itself in this file and isn't baked: [(name, how to bake it)]."""
    out = []
    for s in bpy.data.scenes:
        if s.rigidbody_world and s.rigidbody_world.enabled and not s.rigidbody_world.point_cache.is_baked:
            out.append(("rigid bodies", "points"))
    for ob in bpy.data.objects:
        for m in ob.modifiers:
            if not m.show_render:
                continue
            if m.type in {"CLOTH", "SOFT_BODY"} and not m.point_cache.is_baked:
                out.append((ob.name, "points"))
            elif m.type == "DYNAMIC_PAINT" and m.canvas_settings and \
                    not all(c.point_cache.is_baked for c in m.canvas_settings.canvas_surfaces):
                out.append((ob.name, "points"))
            elif m.type == "PARTICLE_SYSTEM" and m.particle_system.settings.physics_type != "NO" and \
                    m.particle_system.settings.type == "EMITTER" and not m.particle_system.point_cache.is_baked:
                out.append((ob.name, "points"))
            elif m.type == "FLUID" and m.fluid_type == "DOMAIN" and not (
                    m.domain_settings.has_cache_baked_data or m.domain_settings.cache_type == "REPLAY" and
                    os.path.isdir(os.path.join(bpy.path.abspath(m.domain_settings.cache_directory), "data"))):
                out.append((ob.name, "fluid"))
            elif m.type == "NODES" and m.node_group and simulates(m.node_group) and \
                    not (getattr(m, "bakes", None) and all(has_bake(m, b) for b in m.bakes)):
                out.append((ob.name, "nodes"))
    return out


def simulates(tree, seen=None):
    seen = seen or set()
    if tree in seen:
        return False
    seen.add(tree)
    return any(n.type == "SIMULATION_OUTPUT" or getattr(n, "node_tree", None) and simulates(n.node_tree, seen)
               for n in tree.nodes)


def has_bake(m, b):
    folder = bpy.path.abspath(b.directory if b.use_custom_path else os.path.join(m.bake_directory or "", str(b.bake_id)))
    return getattr(b, "bake_target", "") == "PACKED" or os.path.isdir(folder) and bool(os.listdir(folder))


def prepare():
    todo = unbaked()
    scene = bpy.context.scene
    say(note="Working out the physics (" + ", ".join(sorted({n for n, _ in todo})[:3]) + ")…")
    if any(k == "points" for _, k in todo):
        for s in bpy.data.scenes:   # (in memory: then it's saved inside the .blend)
            for ob in s.objects:
                for m in ob.modifiers:
                    c = getattr(m, "point_cache", None) or (m.particle_system.point_cache if m.type == "PARTICLE_SYSTEM" else None)
                    if c and not c.is_baked:
                        c.use_disk_cache = False
                        c.frame_end = max(c.frame_end, ARG["last"])
            if s.rigidbody_world:
                c = s.rigidbody_world.point_cache
                if not c.is_baked:
                    c.frame_end = max(c.frame_end, ARG["last"])
        bpy.ops.ptcache.bake_all(bake=True)
    names = {n for n, k in todo if k == "nodes"}
    if names:
        for ob in scene.objects:
            ob.select_set(ob.name in names)
            for m in ob.modifiers if ob.name in names else ():
                if m.type == "NODES" and hasattr(m, "bake_target"):
                    m.bake_target = "PACKED"
        scene.frame_start, keep = min(scene.frame_start, ARG["first"]), scene.frame_start
        if hasattr(bpy.ops.object, "simulation_nodes_cache_bake"):
            bpy.ops.object.simulation_nodes_cache_bake(selected=True)
        scene.frame_start = keep
    bpy.ops.wm.save_as_mainfile(filepath=ARG["out"], copy=True, compress=True, relative_remap=False)
    say(prepared=True)


# ------------------------------------------------------------------ rendering

def cycles_devices(scene):
    """Renders on the graphics card when this machine has one (servers), else on the processor."""
    if scene.render.engine != "CYCLES":
        return ""
    scene.cycles.device = "CPU"
    if not ARG.get("gpu"):
        return ""
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
    except KeyError:
        return ""
    for kind in ("OPTIX", "CUDA", "HIP", "ONEAPI"):
        try:
            prefs.compute_device_type = kind
            prefs.get_devices()
        except (TypeError, RuntimeError):
            continue
        cards = [d for d in prefs.devices if d.type == kind]
        if cards:
            for d in prefs.devices:
                d.use = d.type == kind
            scene.cycles.device = "GPU"
            return cards[0].name
    return ""


def picture_format(scene, multilayer=False):
    st = scene.render.image_settings
    if multilayer:
        if hasattr(st, "media_type"):
            st.media_type = "MULTI_LAYER_IMAGE"
        st.file_format = "OPEN_EXR_MULTILAYER"
        st.color_depth = "32"
        st.exr_codec = "ZIP"
    elif is_video(st):
        if hasattr(st, "media_type"):
            st.media_type = "IMAGE"
        st.file_format = "PNG"
        st.color_mode = "RGB"
        st.color_depth = "8"
    scene.render.use_file_extension = True


def is_video(st):
    return st.file_format in {"FFMPEG", "AVI_JPEG", "AVI_RAW"} or getattr(st, "media_type", "") == "VIDEO"


def tree_of(scene):
    if hasattr(scene, "compositing_node_group"):
        return scene.compositing_node_group
    return scene.node_tree if scene.use_nodes else None


def all_trees(tree, seen=None):
    seen = [] if seen is None else seen
    if tree and tree not in seen:
        seen.append(tree)
        for n in tree.nodes:
            if n.type == "GROUP":
                all_trees(n.node_tree, seen)
    return seen


def composited(scene):
    return tree_of(scene) if scene.render.use_compositing else None


def file_outputs(scene):
    """Pictures the compositor saves on the side land next to the others."""
    for tree in all_trees(composited(scene)):
        for n in tree.nodes:
            if n.type == "OUTPUT_FILE":
                where = os.path.join(ARG["out"], "extra", re.sub(r"[^\w-]+", "_", n.label or n.name))
                setattr(n, "directory" if hasattr(n, "directory") else "base_path", where)


def frames():
    scene = bpy.context.scene
    card = cycles_devices(scene)
    picture_format(scene)
    file_outputs(scene)
    say(card=card)
    for f in ARG["frames"]:
        t = time.time()
        scene.render.filepath = os.path.join(ARG["out"], "%s%04d" % (ARG["name"], f))
        if f != scene.frame_current:
            scene.frame_set(f)
        bpy.ops.render.render(write_still=True)
        say(frame=f, took=time.time() - t)


def size(scene):
    r = scene.render
    return int(r.resolution_x * r.resolution_percentage / 100), int(r.resolution_y * r.resolution_percentage / 100)


def why_whole(scene):
    """Why one picture of this file can't be split into strips (it's rendered on one computer), or ""."""
    r = scene.render
    if r.engine != "CYCLES":
        return "pictures by " + ("Eevee" if "EEVEE" in r.engine else r.engine.title()) + " can't be split"
    if r.use_multiview:
        return "3D (stereo) pictures can't be split"
    if r.use_freestyle:
        return "pictures with Freestyle lines can't be split"
    if r.use_border:
        return "the file only renders a part of the picture"
    if r.use_sequencer and getattr(getattr(scene, "sequence_editor", None), "strips_all" if hasattr(
            getattr(scene, "sequence_editor", None), "strips_all") else "sequences_all", ()):
        return "the file uses the video editor"
    for tree in all_trees(composited(scene)):
        for n in tree.nodes:
            if n.type == "R_LAYERS" and n.scene not in (None, scene):
                return "its compositing uses more than one scene"
    if not any(v.use for v in scene.view_layers):
        return "it has no view layer"
    return ""


def look():
    scene = bpy.context.scene
    st = scene.render.image_settings
    w, h = size(scene)
    sounds = bool(getattr(scene, "sequence_editor", None)) and scene.render.ffmpeg.audio_codec != "NONE"
    if ARG.get("sound") and sounds:
        try:
            bpy.ops.sound.mixdown(filepath=ARG["sound"], container="FLAC", codec="FLAC")
        except (RuntimeError, TypeError):
            pass
    say(look={"engine": scene.render.engine, "start": scene.frame_start, "end": scene.frame_end, "step": scene.frame_step,
              "current": scene.frame_current, "width": w, "height": h, "video": is_video(st),
              "fps": scene.render.fps / scene.render.fps_base, "whole": why_whole(scene), "camera": bool(scene.camera),
              "needs": wanted(), "physics": sorted({n for n, _ in unbaked()})})


def rows(h, part, parts):
    return h * part // parts, h * (part + 1) // parts


def piece():
    scene = bpy.context.scene
    r = scene.render
    say(card=cycles_devices(scene))
    if scene.frame_current != ARG["frame"]:
        scene.frame_set(ARG["frame"])
    _, h = size(scene)
    y0, y1 = rows(h, ARG["part"], ARG["parts"])
    r.use_border = r.use_crop_to_border = True
    r.border_min_x, r.border_max_x = 0.0, 1.0
    # (half a pixel more: Blender rounds these down, and they aren't exact)
    r.border_min_y, r.border_max_y = (y0 + 0.25) / h, min(1.0, (y1 + 0.25) / h)
    r.use_compositing = r.use_sequencer = False
    for v in scene.view_layers:
        if scene.cycles.use_denoising and v.cycles.use_denoising:
            v.cycles.denoising_store_passes = True
    scene.cycles.use_denoising = False
    picture_format(scene, multilayer=True)
    r.filepath = os.path.join(ARG["out"], "strip-%04d" % ARG["part"])
    t = time.time()
    bpy.ops.render.render(write_still=True)
    say(part=ARG["part"], took=time.time() - t)


# ------------------------------------------------------------------ the whole picture again

def stitch(folder, parts, w, h, dest):
    import numpy
    import OpenImageIO as oiio
    names, planes = [], []   # (newer Blenders write every pass as a part of its own: here all go in one)
    for i in range(parts):
        y0, y1 = rows(h, i, parts)
        f = oiio.ImageInput.open(os.path.join(folder, "strip-%04d.exr" % i))
        if not f:
            raise RuntimeError("strip %d can't be read" % i)
        n = 0
        while f.seek_subimage(n, 0):
            s = f.spec()
            if (s.width, s.height) != (w, y1 - y0):
                raise RuntimeError("strip %d is %d x %d, not %d x %d" % (i, s.width, s.height, w, y1 - y0))
            if i == 0:
                names.append(tuple(s.channelnames))
                planes.append(numpy.zeros((h, w, s.nchannels), numpy.float32))
            if tuple(s.channelnames) != names[n]:
                raise RuntimeError("strip %d has other passes than the first" % i)
            # (Blender counts rows from the bottom)
            planes[n][h - y1:h - y0] = f.read_image(n, 0, 0, s.nchannels, oiio.FLOAT).reshape(y1 - y0, w, s.nchannels)
            n += 1
        f.close()
        if n != len(planes):
            raise RuntimeError("strip %d has fewer passes than the first" % i)
    whole = numpy.concatenate(planes, axis=2)
    spec = oiio.ImageSpec(w, h, whole.shape[2], oiio.FLOAT)
    spec.channelnames = tuple(c for n in names for c in n)
    spec.attribute("compression", "zip")
    out = oiio.ImageOutput.create(dest)
    if not out or not out.open(dest, spec) or not out.write_image(whole):
        raise RuntimeError("the picture couldn't be put together: " + (out.geterror() if out else oiio.geterror()))
    out.close()


def setting(node, name, value):
    """A setting of a node, which newer Blenders keep in an input."""
    prop = name.lower()
    if hasattr(node, prop):
        setattr(node, prop, value)
    elif name in node.inputs:
        node.inputs[name].default_value = value if isinstance(value, bool) else value.title()


def finish():
    scene = bpy.context.scene
    if scene.frame_current != ARG["frame"]:
        scene.frame_set(ARG["frame"])
    w, h = size(scene)
    exr = os.path.join(ARG["out"], "whole.exr")
    stitch(ARG["strips"], ARG["parts"], w, h, exr)
    img = bpy.data.images.load(exr)
    file_outputs(scene)
    tree = composited(scene)
    if tree is None:
        tree = simple_tree(scene)
    scene.render.use_compositing = True
    denoised = scene.cycles.use_denoising
    for t in all_trees(tree):
        for n in [n for n in t.nodes if n.type == "R_LAYERS"]:
            replace(scene, t, n, img, denoised)
    scene.cycles.use_denoising = False
    picture_format(scene)
    scene.render.filepath = os.path.join(ARG["out"], ARG["name"])
    bpy.ops.render.render(write_still=True)
    say(finished=True)


def simple_tree(scene):
    """No compositing in the file: the picture goes straight through."""
    if hasattr(scene, "compositing_node_group"):
        tree = bpy.data.node_groups.new("Server Link", "CompositorNodeTree")
        tree.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
        scene.compositing_node_group = tree
        out = tree.nodes.new("NodeGroupOutput")
    else:
        scene.use_nodes = True
        tree = scene.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("CompositorNodeComposite")
    first = tree.nodes.new("CompositorNodeRLayers")
    first.layer = next(v.name for v in scene.view_layers if v.use)
    tree.links.new(first.outputs["Image"], out.inputs[0])
    return tree


def replace(scene, tree, node, img, denoised):
    """What came out of the render now comes out of the picture's file, without its noise."""
    layer = node.layer
    links = [(l.from_socket.name, l.to_socket) for o in node.outputs for l in o.links]
    if not links:
        tree.nodes.remove(node)
        return
    src = tree.nodes.new("CompositorNodeImage")
    src.image = img
    if src.has_layers:
        src.layer = layer
    names = {o.name: o for o in src.outputs}
    color = names.get("Combined") or names.get("Image")
    view = scene.view_layers.get(layer)
    out = {"Noisy Image": color, "Image": color}
    if denoised and view and view.cycles.use_denoising:
        if "Denoising Normal" not in names:
            raise RuntimeError("the strips lack what noise removal needs")
        d = tree.nodes.new("CompositorNodeDenoise")
        setting(d, "Prefilter", scene.cycles.denoising_prefilter)
        if hasattr(scene.cycles, "denoising_quality"):
            setting(d, "Quality", scene.cycles.denoising_quality)
        setting(d, "HDR", True) if "HDR" in d.inputs else setattr(d, "use_hdr", True)
        tree.links.new(color, d.inputs["Image"])
        if "ALBEDO" in scene.cycles.denoising_input_passes:
            tree.links.new(names["Denoising Albedo"], d.inputs["Albedo"])
        if "NORMAL" in scene.cycles.denoising_input_passes:
            tree.links.new(names["Denoising Normal"], d.inputs["Normal"])
        out["Image"] = d.outputs[0]
    if any(n == "Alpha" for n, _ in links):
        sep = tree.nodes.new("CompositorNodeSeparateColor")
        tree.links.new(color, sep.inputs[0])
        out["Alpha"] = sep.outputs["Alpha"]
    missing = set()
    for name, to in links:
        sock = out.get(name) or names.get(name)
        if sock:
            tree.links.new(sock, to)
        else:
            missing.add(name)
    tree.nodes.remove(node)
    if missing:
        raise RuntimeError("the compositing needs " + ", ".join(sorted(missing)))


try:
    if FOLDER:
        windows_paths()
    if "out" in ARG:
        os.makedirs(os.path.dirname(ARG["out"]) if STEP == "prepare" else ARG["out"], exist_ok=True)
    {"look": look, "prepare": prepare, "frames": frames, "piece": piece, "finish": finish}[STEP]()
except Exception as e:  # noqa: BLE001 - told to the person
    traceback.print_exc()
    say(error=str(e).strip() or type(e).__name__)
    sys.stdout.flush()
    os._exit(3)
