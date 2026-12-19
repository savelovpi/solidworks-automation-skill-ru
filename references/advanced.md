# Advanced Features Reference

> These examples describe the underlying API. For agent actions, use only enabled [local MCP tools](mcp-server.md) and observe their path and approval checks. If a capability is unavailable, report the limitation.

## Contents

- [Custom properties](#custom-properties)
- [Design tables and configurations](#design-tables-and-configurations)
- [Sheet metal](#sheet-metal)
- [Weldments](#weldments)

## Custom properties

```python
# Get the property manager.
# Empty string = file-level properties; configuration name = configuration-specific properties.
props = model.Extension.CustomPropertyManager("")

# Read a property.
val = ""
resolved = ""
was_resolved = False
is_linked = False
result = props.Get6("Description", False, val, resolved, was_resolved, is_linked)
# resolved contains the evaluated value.

# Write/update a property.
# Types: 30=text, 2=number, 11=Yes/No, 64=date.
props.Add3("Description", 30, "Main shaft Rev A", 1)  # 1=overwrite
props.Add3("Material", 30, "Steel 1045", 1)
props.Add3("Weight", 2, "2.5", 1)
props.Add3("PartNumber", 30, "PN-001-001", 1)

# Get all property names.
count = props.Count
names = props.GetNames()
```

## Design tables and configurations

### Configuration management

```python
from scripts.sw_document_data import (
    activate_configuration,
    create_configuration,
    inspect_configurations,
    update_dimension_mm,
)

# Create and activate using the official AddConfiguration3; reuse an existing name idempotently by default.
created = create_configuration(
    model,
    "Machining",
    comment="CNC operating condition",
    alternate_name="MACHINED",
)

# Use official ShowConfiguration2; verify the active configuration name rather than the COM return value alone.
activated = activate_configuration(model, "Machining")

# Use explicit VT_ARRAY|VT_BSTR for the target configuration; lengths are converted to the API's internal meters.
dimension = update_dimension_mm(
    model,
    "D1@Boss-Extrude1",
    50.0,
    configuration_mode="specific",
    configuration_names=["Machining"],
)

evidence = inspect_configurations(model)
```

Configuration creation, switching, configuration-level dimensions/properties and save/reopen readback were previously tested upstream on SW2026. `AddConfiguration3`
automatically activates the new configuration, so a repeated `ShowConfiguration2` call may return `False`. The executor records the raw
return value but uses `ConfigurationManager.ActiveConfiguration.Name` readback and rebuild results as success evidence.
Design tables, derived configurations, display states and large suppression matrices remain outside the validated `pilot` scope.

## Sheet metal

### Basic operations

```python
from scripts.sw_sheet_metal import BaseFlangeSpec, create_base_flange

# Create and exit an open or closed sketch before using the modern FeatureData API.
feature = create_base_flange(
    model,
    sketch_name,
    BaseFlangeSpec(
        thickness=0.002,
        bend_radius=0.0025,
        depth=0.100,
        k_factor=0.42,
    ),
)
```

This wrapper uses `CreateDefinition(swFmBaseFlange)`, `IBaseFlangeFeatureData.Initialize`
and `CreateFeature` rather than guessing deprecated long-argument interfaces. Upstream SW2026 SP01.1 testing covered an open U-shaped profile,
two real bends and save/reopen. Edge flanges, miter flanges and lofted bends remain subject to `pilot` gates.

### Flat-pattern export

```python
from scripts.sw_export import export_flat_pattern_dxf

# Save the part first; the default option mask is flat-pattern geometry (1) + bend lines (4).
export_flat_pattern_dxf(model, dxfPath, include_bend_lines=True)
```

The fifth argument of `ExportToDWG2` is an alignment array of 12 doubles. The eighth argument is
the sheet-metal option mask. Do not mistake multiple Boolean arguments for outline/bend-line/sketch/hidden-edge flags.

### Sheet-metal parameters

```python
# Get sheet-metal feature data.
feat = model.FeatureByName("Sheet-Metal1")
sheet_metal_data = feat.GetDefinition()
thickness = sheet_metal_data.Thickness    # Sheet thickness
bend_radius = sheet_metal_data.BendRadius # Bend radius
```

## Weldments

### Cut list

```python
from scripts.sw_weldment import (
    create_structural_member,
    ensure_cut_list,
    export_cut_list_csv,
    set_cut_list_properties,
    weldment_evidence,
)

member = create_structural_member(
    model,
    profile_path,
    [sketch_segments],
    apply_corner_treatment=True,
)
ensure_cut_list(model)
set_cut_list_properties(model, {"PROFILE_DESIGNATION": "HSS1x1x16ga"})
evidence = weldment_evidence(model)
export_cut_list_csv(evidence, csv_path)
```

In SW2026, Python IDispatch may expose `InsertWeldmentCutList2` as a pseudo-property with value
`None`. The wrapper invokes it with `DISPATCH_METHOD` using DISPID 174,
confirmed by the local type library. The rectangular-frame regression groups bodies by their longest bounding-box dimension and creates two
actual `CutListFolder` entries instead of incorrectly merging members of different lengths.

### Structural members

```python
from scripts.sw_weldment import create_weldment_profile

# Complete and exit the closed profile sketch in the profile document; profile/BOM provenance properties may be added.
profile = create_weldment_profile(
    profile_model,
    profile_sketch,
    profile_path,
    properties={"DESCRIPTION": "HSS1x1x16ga", "MATERIAL": "steel_a500b"},
)
```

`create_structural_member()` uses `CreateStructuralMemberGroup` and the latest
`InsertStructuralWeldment5`, marshaling both path segments and groups as `VT_ARRAY | VT_DISPATCH`
SAFEARRAYs. Callers need not guess long argument lists or depend on the current selection set.
