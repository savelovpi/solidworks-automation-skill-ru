# The caller supplies only the verified interop directory and a UTF-8 JSON request on stdin.
param([Parameter(Mandatory=$true)][string]$InteropRoot)
$ErrorActionPreference = 'Stop'
if ($InteropRoot -notmatch '^[A-Za-z]:[\\/]' -or $InteropRoot -match '(^|[\\/])\.\.([\\/]|$)') {
    throw 'An absolute local SOLIDWORKS interop directory is required.'
}

[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
$request = [Console]::In.ReadToEnd()
if ([string]::IsNullOrWhiteSpace($request) -or [Text.Encoding]::UTF8.GetByteCount($request) -gt 1048576) {
    throw 'Native request must contain 1..1048576 UTF-8 bytes.'
}

$dll = [IO.Path]::Combine($InteropRoot, 'SolidWorks.Interop.sldworks.dll')
$constants = [IO.Path]::Combine($InteropRoot, 'SolidWorks.Interop.swconst.dll')
$source = [IO.Path]::Combine($PSScriptRoot, 'sw_native_wire.cs')
Add-Type -LiteralPath $dll
Add-Type -LiteralPath $constants
Add-Type -TypeDefinition ([IO.File]::ReadAllText($source)) -ReferencedAssemblies @($dll, $constants, 'System.Web.Extensions', 'System.Core')
[NativeWireTools]::Run($request)
