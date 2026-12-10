# -*- coding: utf-8 -*-
"""验证 UE 5.8.4 Transient 程序化 PBR 材质节点连接与编译（不写盘、不生成关卡 Actor）。"""
import json
import time
import urllib.request

UE_URL = "http://127.0.0.1:30010/remote/object/call"

UE_CODE = r'''
import unreal

tp = unreal.find_object(None, "/Engine/Transient")
mel = unreal.MaterialEditingLibrary

def test_noise_mat():
    name = "M_ExpA_Probe_Noise"
    mat = unreal.find_object(tp, name)
    if mat is None:
        mat = unreal.new_object(unreal.Material, outer=tp, name=name)
    mel.delete_all_material_expressions(mat)

    wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -900, -100)
    noise = mel.create_material_expression(mat, unreal.MaterialExpressionNoise, -650, -100)
    noise.set_editor_property("scale", 0.04)
    noise.set_editor_property("levels", 3)
    noise.set_editor_property("output_min", 0.0)
    noise.set_editor_property("output_max", 1.0)
    mel.connect_material_expressions(wp, "", noise, "Position")

    c_a = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -650, -320)
    c_a.set_editor_property("constant", unreal.LinearColor(0.22, 0.24, 0.26, 1.0))
    c_b = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -650, -210)
    c_b.set_editor_property("constant", unreal.LinearColor(0.32, 0.34, 0.36, 1.0))

    lerp = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -350, -200)
    mel.connect_material_expressions(c_a, "", lerp, "A")
    mel.connect_material_expressions(c_b, "", lerp, "B")
    mel.connect_material_expressions(noise, "", lerp, "Alpha")
    mel.connect_material_property(lerp, "", unreal.MaterialProperty.MP_BASE_COLOR)

    r_a = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -650, 120)
    r_a.set_editor_property("r", 0.70)
    r_b = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -650, 200)
    r_b.set_editor_property("r", 0.92)
    r_lerp = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -350, 140)
    mel.connect_material_expressions(r_a, "", r_lerp, "A")
    mel.connect_material_expressions(r_b, "", r_lerp, "B")
    mel.connect_material_expressions(noise, "", r_lerp, "Alpha")
    mel.connect_material_property(r_lerp, "", unreal.MaterialProperty.MP_ROUGHNESS)

    met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -350, 260)
    met.set_editor_property("r", 0.05)
    mel.connect_material_property(met, "", unreal.MaterialProperty.MP_METALLIC)

    mel.recompile_material(mat)
    print("NOISE_MAT_OK:", mat.get_path_name())

def test_grid_mat():
    name = "M_ExpA_Probe_Grid"
    mat = unreal.find_object(tp, name)
    if mat is None:
        mat = unreal.new_object(unreal.Material, outer=tp, name=name)
    mel.delete_all_material_expressions(mat)

    wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -1100, -100)
    div = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -900, -100)
    div.set_editor_property("const_b", 100.0)
    mel.connect_material_expressions(wp, "", div, "A")

    frac = mel.create_material_expression(mat, unreal.MaterialExpressionFrac, -740, -100)
    mel.connect_material_expressions(div, "", frac, "")

    mx = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -580, -180)
    mx.set_editor_property("r", True)
    mx.set_editor_property("g", False)
    mx.set_editor_property("b", False)
    mel.connect_material_expressions(frac, "", mx, "")

    my = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -580, -40)
    my.set_editor_property("r", False)
    my.set_editor_property("g", True)
    my.set_editor_property("b", False)
    mel.connect_material_expressions(frac, "", my, "")

    sx = mel.create_material_expression(mat, unreal.MaterialExpressionStep, -420, -180)
    sx.set_editor_property("const_y", 0.04)
    mel.connect_material_expressions(mx, "", sx, "X")

    sy = mel.create_material_expression(mat, unreal.MaterialExpressionStep, -420, -40)
    sy.set_editor_property("const_y", 0.04)
    mel.connect_material_expressions(my, "", sy, "X")

    # Wait: Step(y, x) returns 1 if x >= y else 0; let's check property names of Step!
    print("STEP_PROPS:", [p for p in dir(sx) if "const" in p.lower() or "edge" in p.lower()])

    mul = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, -260, -110)
    mel.connect_material_expressions(sx, "", mul, "A")
    mel.connect_material_expressions(sy, "", mul, "B")

    c_line = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -420, -340)
    c_line.set_editor_property("constant", unreal.LinearColor(0.06, 0.08, 0.10, 1.0))
    c_tile = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -420, -250)
    c_tile.set_editor_property("constant", unreal.LinearColor(0.18, 0.21, 0.25, 1.0))

    lerp = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -120, -200)
    mel.connect_material_expressions(c_line, "", lerp, "A")
    mel.connect_material_expressions(c_tile, "", lerp, "B")
    mel.connect_material_expressions(mul, "", lerp, "Alpha")
    mel.connect_material_property(lerp, "", unreal.MaterialProperty.MP_BASE_COLOR)

    mel.recompile_material(mat)
    print("GRID_MAT_OK:", mat.get_path_name())

test_noise_mat()
test_grid_mat()

# 同时检查 PointLight 属性名（UE 5.8 确认 intensity_units / temperature / source_radius 等）
pl_cls = unreal.PointLightComponent
print("PL_PROPS:", [n for n in ["intensity", "attenuation_radius", "light_color", "temperature", "use_temperature", "source_radius", "soft_source_radius", "cast_shadows", "intensity_units"] if hasattr(pl_cls, n)])
'''

def main():
    t0 = time.time()
    payload = json.dumps({
        "objectPath": "/Script/PythonScriptPlugin.Default__PythonScriptLibrary",
        "functionName": "ExecutePythonCommandEx",
        "parameters": {
            "PythonCommand": UE_CODE,
            "ExecutionMode": "ExecuteFile",
            "FileExecutionScope": "Private",
        },
        "generateTransaction": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        UE_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    print(f"ELAPSED: {time.time() - t0:.2f}s")
    print("ReturnValue:", data.get("ReturnValue"))
    print("CommandResult:", data.get("CommandResult"))
    for line in data.get("LogOutput", []):
        print(f"[{line.get('Type')}] {line.get('Output')}")

if __name__ == "__main__":
    main()
