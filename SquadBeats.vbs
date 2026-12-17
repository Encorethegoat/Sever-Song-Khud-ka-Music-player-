Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)

Function IsServerUp()
    On Error Resume Next
    Set http = CreateObject("MSXML2.XMLHTTP")
    http.Open "GET", "http://127.0.0.1:8000/api/health", False
    http.Send
    IsServerUp = (Err.Number = 0 And http.Status = 200)
    On Error GoTo 0
End Function

If Not IsServerUp() Then
    ' Check if core Python packages are installed; if not, run first-time setup once
    pyCheck = WshShell.Run("cmd /c (py -3 -c ""import fastapi,uvicorn,httpx"" 2>nul || python -c ""import fastapi,uvicorn,httpx"" 2>nul)", 0, True)
    If pyCheck <> 0 Then
        WshShell.CurrentDirectory = baseDir
        WshShell.Run """" & baseDir & "\Start_SquadBeats.bat""", 1, False
        WScript.Quit
    End If

    pyCmd = ""
    localPyw = WshShell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Python\pythoncore-3.14-64\pythonw.exe"
    If fso.FileExists(localPyw) Then
        pyCmd = """" & localPyw & """"
    Else
        If WshShell.Run("cmd /c where pyw >nul 2>&1", 0, True) = 0 Then
            pyCmd = "pyw -3"
        ElseIf WshShell.Run("cmd /c where pythonw >nul 2>&1", 0, True) = 0 Then
            pyCmd = "pythonw"
        Else
            pyCmd = "python"
        End If
    End If

    WshShell.CurrentDirectory = baseDir
    WshShell.Run pyCmd & " """ & baseDir & "\backend\server.py""", 0, False

    For i = 1 To 25
        WScript.Sleep 400
        If IsServerUp() Then Exit For
    Next
End If

WshShell.Run "http://127.0.0.1:8000", 1, False
