using System;
using System.Collections;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace SwAutomation.SolidWorks
{
    /// <summary>
    /// Create a hold line face fillet using the typed SOLIDWORKS PIA setter.
    /// </summary>
    internal static class HoldLineBridge
    {
        private const double ToleranceM = 1e-5;
        private const string FeatureName = "Advanced_Hold_Line_Fillet";

        /// <summary>
        /// The first command-line argument is the active document title from Python.
        /// </summary>
        [STAThread]
        private static int Main(string[] args)
        {
            Console.OutputEncoding = Encoding.UTF8;
            var result = new Dictionary<string, object>();
            try
            {
                if (args.Length != 1 || String.IsNullOrWhiteSpace(args[0]))
                {
                    throw new ArgumentException("Supply the active SOLIDWORKS document title");
                }

                CreateHoldLineFillet(args[0], result);
                result["status"] = "verified";
                Console.WriteLine(ToJson(result));
                return 0;
            }
            catch (Exception exception)
            {
                result["status"] = "blocked";
                result["errorType"] = exception.GetType().FullName;
                result["error"] = exception.Message;
                Console.WriteLine(ToJson(result));
                return 2;
            }
        }

        /// <summary>
        /// Attach to SOLIDWORKS, locate face sets and a hold line by geometry, and create the feature.
        /// </summary>
        private static void CreateHoldLineFillet(string expectedTitle, IDictionary<string, object> result)
        {
            var application = (ISldWorks)Marshal.GetActiveObject("SldWorks.Application");
            IModelDoc2 model = application.IActiveDoc2 as IModelDoc2;
            if (model == null)
            {
                throw new InvalidOperationException("SOLIDWORKS has no active document");
            }

            string actualTitle = model.GetTitle();
            result["expectedTitle"] = expectedTitle;
            result["actualTitle"] = actualTitle;
            if (!String.Equals(actualTitle, expectedTitle, StringComparison.OrdinalIgnoreCase))
            {
                throw new InvalidOperationException(
                    String.Format("Unexpected active document. Expected {0}, found {1}", expectedTitle, actualTitle));
            }

            var part = model as IPartDoc;
            if (part == null)
            {
                throw new InvalidOperationException("The active SOLIDWORKS document must be a part");
            }

            object[] bodies = AsObjectArray(part.GetBodies2((int)swBodyType_e.swSolidBody, false));
            if (bodies.Length != 1)
            {
                throw new InvalidOperationException(String.Format("Expected one solid body, found {0}", bodies.Length));
            }

            var body = (IBody2)bodies[0];
            IFace2 innerTop = FindUniqueFace(body, delegate(double[] box)
            {
                return Near(box[1], -0.025) && Near(box[4], 0.021)
                    && Near(box[2], 0.016) && Near(box[5], 0.016);
            });
            IFace2 outerTop = FindUniqueFace(body, delegate(double[] box)
            {
                return Near(box[1], 0.021) && Near(box[4], 0.025)
                    && Near(box[2], 0.016) && Near(box[5], 0.016);
            });
            IFace2 side = FindUniqueFace(body, delegate(double[] box)
            {
                return Near(box[1], 0.025) && Near(box[4], 0.025);
            });
            IEdge holdLine = FindUniqueEdge(body, delegate(double[] first, double[] second)
            {
                return Near(Math.Abs(first[0] - second[0]), 0.060)
                    && Near(first[1], 0.021) && Near(second[1], 0.021)
                    && Near(first[2], 0.016) && Near(second[2], 0.016);
            });

            var attempts = new List<object>();
            Feature feature = null;
            foreach (IFace2 top in new[] { innerTop, outerTop })
            {
                foreach (string encoding in new[] { "object-array", "edge-array" })
                {
                    var attempt = new Dictionary<string, object>();
                    attempt["top"] = Object.ReferenceEquals(top, innerTop) ? "inner" : "outer";
                    attempt["encoding"] = encoding;
                    try
                    {
                        model.ClearSelection2(true);
                        if (!((IEntity)top).Select2(false, 2)
                            || !((IEntity)side).Select2(true, 4)
                            || !((IEntity)holdLine).Select2(true, 8))
                        {
                            throw new InvalidOperationException("Could not select the face sets or hold line");
                        }

                        var data = model.FeatureManager.CreateDefinition(
                            (int)swFeatureNameID_e.swFmFillet) as ISimpleFilletFeatureData2;
                        if (data == null || !data.Initialize((int)swSimpleFilletType_e.swFaceFillet))
                        {
                            throw new InvalidOperationException("ISimpleFilletFeatureData2 initialization failed");
                        }

                        data.ConicTypeForCrossSectionProfile =
                            (int)swFeatureFilletProfileType_e.swFeatureFilletCircular;
                        data.SetFaces(1, new object[] { top });
                        data.SetFaces(2, new object[] { side });
                        data.HoldLines = encoding == "edge-array"
                            ? (object)new IEdge[] { holdLine }
                            : (object)new object[] { holdLine };

                        int count = data.GetHoldLineCount();
                        attempt["holdLineCountBeforeCreate"] = count;
                        attempt["faceSet1Count"] = data.GetFaceCount(1);
                        attempt["faceSet2Count"] = data.GetFaceCount(2);
                        if (count != 1)
                        {
                            throw new InvalidOperationException(
                                String.Format("Hold line count after setting HoldLines: {0}", count));
                        }

                        feature = model.FeatureManager.CreateFeature(data);
                        if (feature == null)
                        {
                            throw new InvalidOperationException("CreateFeature returned null");
                        }
                        feature.Name = FeatureName;
                        if (!model.ForceRebuild3(false))
                        {
                            throw new InvalidOperationException("Hold line fillet rebuild failed");
                        }

                        var persistedData = feature.GetDefinition() as ISimpleFilletFeatureData2;
                        if (persistedData == null)
                        {
                            throw new InvalidOperationException("Cannot read the hold line fillet FeatureData");
                        }
                        bool selectionAccess = persistedData.AccessSelections(model, null);
                        int persistedCount = persistedData.GetHoldLineCount();
                        if (selectionAccess)
                        {
                            persistedData.ReleaseSelectionAccess();
                        }
                        attempt["persistedHoldLineCount"] = persistedCount;
                        attempt["featureType"] = feature.GetTypeName2();
                        attempt["created"] = persistedCount == 1;
                        attempts.Add(attempt);
                        if (persistedCount != 1)
                        {
                            throw new InvalidOperationException(
                                String.Format("Persisted hold line count: {0}", persistedCount));
                        }

                        result["backend"] = "csharp-pia";
                        result["featureName"] = FeatureName;
                        result["holdLineCount"] = persistedCount;
                        result["attempts"] = attempts;
                        return;
                    }
                    catch (Exception exception)
                    {
                        attempt["created"] = false;
                        attempt["errorType"] = exception.GetType().FullName;
                        attempt["error"] = exception.Message;
                        attempts.Add(attempt);
                    }
                }
            }

            result["backend"] = "csharp-pia";
            result["attempts"] = attempts;
            throw new InvalidOperationException("The C# PIA HoldLines property did not produce a readable hold line fillet");
        }

        /// <summary>Find a unique face by its bounding box.</summary>
        private static IFace2 FindUniqueFace(IBody2 body, Predicate<double[]> predicate)
        {
            var matches = new List<IFace2>();
            foreach (object item in AsObjectArray(body.GetFaces()))
            {
                var face = (IFace2)item;
                if (predicate(AsDoubleArray(face.GetBox())))
                {
                    matches.Add(face);
                }
            }
            if (matches.Count != 1)
            {
                throw new InvalidOperationException(String.Format("Matching faces: {0}", matches.Count));
            }
            return matches[0];
        }

        /// <summary>Find a unique hold line edge by its endpoints.</summary>
        private static IEdge FindUniqueEdge(
            IBody2 body,
            Func<double[], double[], bool> predicate)
        {
            var matches = new List<IEdge>();
            foreach (object item in AsObjectArray(body.GetEdges()))
            {
                var edge = (IEdge)item;
                var start = edge.GetStartVertex() as IVertex;
                var end = edge.GetEndVertex() as IVertex;
                if (start != null && end != null
                    && predicate(AsDoubleArray(start.GetPoint()), AsDoubleArray(end.GetPoint())))
                {
                    matches.Add(edge);
                }
            }
            if (matches.Count != 1)
            {
                throw new InvalidOperationException(String.Format("Matching hold lines: {0}", matches.Count));
            }
            return matches[0];
        }

        /// <summary>Convert a COM SAFEARRAY to an object array.</summary>
        private static object[] AsObjectArray(object value)
        {
            var array = value as Array;
            if (array == null)
            {
                return new object[0];
            }
            var result = new object[array.Length];
            int index = 0;
            foreach (object item in array)
            {
                result[index++] = item;
            }
            return result;
        }

        /// <summary>Convert a COM SAFEARRAY to a double array.</summary>
        private static double[] AsDoubleArray(object value)
        {
            var array = value as Array;
            if (array == null)
            {
                return new double[0];
            }
            var result = new double[array.Length];
            int index = 0;
            foreach (object item in array)
            {
                result[index++] = Convert.ToDouble(item);
            }
            return result;
        }

        /// <summary>Compare coordinates with a tolerance in meters.</summary>
        private static bool Near(double left, double right)
        {
            return Math.Abs(left - right) <= ToleranceM;
        }

        /// <summary>Generate JSON without external dependencies.</summary>
        private static string ToJson(object value)
        {
            if (value == null)
            {
                return "null";
            }
            var text = value as string;
            if (text != null)
            {
                return "\"" + text.Replace("\\", "\\\\").Replace("\"", "\\\"")
                    .Replace("\r", "\\r").Replace("\n", "\\n") + "\"";
            }
            if (value is bool)
            {
                return (bool)value ? "true" : "false";
            }
            var dictionary = value as IDictionary;
            if (dictionary != null)
            {
                var items = new List<string>();
                foreach (DictionaryEntry entry in dictionary)
                {
                    items.Add(ToJson(Convert.ToString(entry.Key)) + ":" + ToJson(entry.Value));
                }
                return "{" + String.Join(",", items.ToArray()) + "}";
            }
            var enumerable = value as IEnumerable;
            if (enumerable != null)
            {
                var items = new List<string>();
                foreach (object item in enumerable)
                {
                    items.Add(ToJson(item));
                }
                return "[" + String.Join(",", items.ToArray()) + "]";
            }
            return Convert.ToString(value, System.Globalization.CultureInfo.InvariantCulture);
        }
    }
}
