# Approximate sprockets for visual checks

The pilot implementation in `scripts/sw_sprocket.py` extrudes a polygonal tooth outline with a bore. It supports visual and envelope checks. Chain engagement, strength, service life and manufacturing compliance remain unverified. Keep the result marked `review_required`.

## Example input

```json
{"chain_pitch_mm": 12.7, "roller_diameter_mm": 7.92, "teeth": 17, "thickness_mm": 6, "bore_diameter_mm": 10}
```

The nominal root diameter is the pitch diameter minus the roller diameter. The polygon can have a smaller minimum diameter. The bore check uses the measured polygon limit, `profile_min_diameter_mm`. This field describes a geometric boundary and carries no fit or meshing tolerance.

## Review

- Use a new empty part. A failure during sketching or extrusion may leave intermediate features. If no approved MCP tool covers this operation, report that limitation.
- Regenerate for changed inputs. The sketch is only partially constrained and lacks complete parametric relationships.
- The feature builder leaves saving and exporting to the caller. Use an unused project path.
- Verify one solid, tooth count, thickness, bore, volume and bounding box after reopening. Inspect requested STEP exports and previews independently. State the tooth approximation in the delivery notes.
