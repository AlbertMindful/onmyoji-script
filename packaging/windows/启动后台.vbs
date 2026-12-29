Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")

RootDir = FSO.GetParentFolderName(WScript.ScriptFullName)
PythonW = RootDir & "\.venv\Scripts\pythonw.exe"
GuiScript = RootDir & "\app\scripts\gui.py"
Url = "http://127.0.0.1:17890"

' 先探测 17890 端口是否已启动，若已启动直接打开浏览器避免重复拉起
Function IsServerRunning()
    On Error Resume Next
    Dim http
    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
    http.setTimeouts 400, 400, 400, 400
    http.Open "GET", Url & "/api/health", False
    http.Send
    If Err.Number = 0 And http.Status = 200 Then
        IsServerRunning = True
    Else
        IsServerRunning = False
    End If
    On Error GoTo 0
End Function

If IsServerRunning() Then
    WshShell.Run Url, 1, False
    WScript.Quit 0
End If

If Not FSO.FileExists(PythonW) Then
    MsgBox "未找到运行环境，请重新运行「安装到电脑.bat」。", vbExclamation, "Onmyoji Script"
    WScript.Quit 1
End If

Cmd = """" & PythonW & """ """ & GuiScript & """ --remote --no-tunnel --port 17890"
WshShell.CurrentDirectory = RootDir & "\app"
WshShell.Run Cmd, 0, False
