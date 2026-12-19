# Local API references

Check the installed SOLIDWORKS type library and local API Help for the target release. Use only locations authorized for reading. If evidence is insufficient, report the missing member or version and leave the operation unverified. Do not install dependencies, fetch online content or run embedded samples.

Look up `swDwgPaperSizes_e` for sheet codes and `swDwgTemplates_e` for the custom format value. Confirm `IDrawingDoc.SetupSheet6` argument order, `IModelDocExtension.LoadDraftingStandard`, `ISheet.GetProperties2` and `ISheet.GetTemplateName`. Treat the native call, its return value and the reopened sheet as separate pieces of evidence.

Manual reference links include [paper sizes](https://help.solidworks.com/2026/English/api/swconst/SOLIDWORKS.Interop.swconst~SOLIDWORKS.Interop.swconst.swDwgPaperSizes_e.html), [drafting standards](https://help.solidworks.com/2021/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IModelDocExtension~LoadDraftingStandard.html), [sheet properties](https://help.solidworks.com/2025/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.ISheet~GetProperties2.html).
