Option Explicit
' Gensh launcher: starts the local server (if needed) and opens the app window.

Dim fso, sh, root, url, i, py, chrome, edge, profile, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

root = fso.GetParentFolderName(WScript.ScriptFullName)
url = "http://127.0.0.1:8770"

Function Healthy()
  On Error Resume Next
  Dim xhr
  Set xhr = CreateObject("MSXML2.ServerXMLHTTP.6.0")
  xhr.setTimeouts 700, 700, 1200, 1200
  xhr.Open "GET", url & "/api/health", False
  xhr.Send
  Healthy = (Err.Number = 0 And xhr.Status = 200)
  If Err.Number <> 0 Then Healthy = False
  On Error GoTo 0
End Function

If Not Healthy() Then
  py = "pythonw.exe"
  Dim cand
  cand = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe")
  If fso.FileExists(cand) Then py = cand
  sh.CurrentDirectory = root
  On Error Resume Next
  sh.Run """" & py & """ """ & root & "\app.py""", 0, False
  On Error GoTo 0
  For i = 1 To 50
    WScript.Sleep 300
    If Healthy() Then Exit For
  Next
End If

chrome = ""
Dim cp
cp = Array( _
  sh.ExpandEnvironmentStrings("%ProgramFiles%\Google\Chrome\Application\chrome.exe"), _
  sh.ExpandEnvironmentStrings("%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"), _
  sh.ExpandEnvironmentStrings("%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"))
For Each cand In cp
  If chrome = "" And fso.FileExists(cand) Then chrome = cand
Next

profile = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Gensh\chrome"

If chrome <> "" Then
  cmd = """" & chrome & """ --app=" & url & "/ --window-size=1480,940 --user-data-dir=""" & profile & _
        """ --no-first-run --no-default-browser-check --disable-features=Translate,msEdgeTranslate --autoplay-policy=no-user-gesture-required"
  sh.Run cmd, 1, False
Else
  edge = sh.ExpandEnvironmentStrings("%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe")
  If fso.FileExists(edge) Then
    cmd = """" & edge & """ --app=" & url & "/ --window-size=1480,940 --user-data-dir=""" & profile & """ --no-first-run"
    sh.Run cmd, 1, False
  Else
    sh.Run url, 1, False
  End If
End If
