package main

import (
	"bytes"
	"debug/pe"
	"os"
	"path/filepath"
	"testing"

	"github.com/tc-hib/winres"
)

func windowsBinary(t *testing.T, path string) *pe.File {
	t.Helper()
	binary, err := pe.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { binary.Close() })
	if binary.Machine != pe.IMAGE_FILE_MACHINE_AMD64 {
		t.Fatalf("%s 的目标架构不是 x64", path)
	}
	return binary
}

func checkAppIcon(t *testing.T, path string) {
	t.Helper()
	exe, err := os.Open("THU-Days.exe")
	if err != nil {
		t.Fatal(err)
	}
	defer exe.Close()
	resources, err := winres.LoadFromEXE(exe)
	if err != nil {
		t.Fatal(err)
	}
	launcher, err := resources.GetIcon(winres.ID(1))
	if err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	window, err := winres.LoadICO(bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	// SaveICO 将不同尺寸按同一顺序写出，便于比较全部图像。
	var got, want bytes.Buffer
	if err := launcher.SaveICO(&got); err != nil {
		t.Fatal(err)
	}
	if err := window.SaveICO(&want); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got.Bytes(), want.Bytes()) {
		t.Fatal("Windows 启动器和主窗口的图标不一致")
	}
}

func TestWindowsBundle(t *testing.T) {
	binary := windowsBinary(t, "THU-Days.exe")
	if binary.OptionalHeader.(*pe.OptionalHeader64).Subsystem != pe.IMAGE_SUBSYSTEM_WINDOWS_GUI {
		t.Fatal("应用需要采用 Windows 图形界面模式")
	}
	payload, err := os.ReadFile("bundle.zip")
	if err != nil {
		t.Fatal(err)
	}
	found := false
	for _, section := range binary.Sections {
		if int(section.Size) >= len(payload) {
			data, err := section.Data()
			if err != nil {
				t.Fatal(err)
			}
			if bytes.Contains(data, payload) {
				found = true
				break
			}
		}
	}
	if !found {
		t.Fatal("Windows 程序中缺少完整的资源包")
	}
	base := filepath.Join(t.TempDir(), "清华 年度总结")
	root, err := install(base, "first", bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		t.Fatal(err)
	}
	checkAppIcon(t, filepath.Join(root, "static", "THU-Days.ico"))
	for _, path := range []string{
		"pythonw.exe", "python312.dll", "_asyncio.pyd", "_overlapped.pyd", "Crypto/Cipher/_raw_aes.pyd",
		"webview/lib/runtimes/win-x64/native/WebView2Loader.dll",
		"_cffi_backend.cp312-win_amd64.pyd", "clr_loader/ffi/dlls/amd64/ClrLoader.dll",
	} {
		windowsBinary(t, filepath.Join(root, path))
	}
	for _, path := range []string{
		"python312._pth", "python312.zip", "desktop_main.py", "templates/campus.html", "static/login.js", "VERSION",
		"native_window.py", "school_auth.py", "static/native.js", "webview/__init__.py", "webview/js/api.js",
		"embedded_auth.py", "embedded_windows.py",
		"webview/platforms/winforms.py", "webview/platforms/edgechromium.py",
		"webview/lib/Microsoft.Web.WebView2.Core.dll", "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
		"clr.py", "pythonnet/runtime/Python.Runtime.dll", "cffi/__init__.py", "pycparser/__init__.py",
		"typing_extensions.py", "bottle.py", "proxy_tools/__init__.py",
		"static/campus.css", "static/overview.js", "static/journal.js", "templates/navigation.html",
		"static/annual.js", "static/annual.css", "campus_history.py", "campus_api.py", "campus_http.py",
		"httpx/__init__.py", "httpcore/__init__.py", "certifi/cacert.pem", "anyio/_backends/_asyncio.py",
		"bs4/__init__.py", "bs4/builder/_htmlparser.py", "soupsieve/__init__.py",
		"campus_imports.py", "campus_calendar.py", "campus_sports.py", "tzdata/zoneinfo/Asia/Shanghai",
		"openpyxl/__init__.py", "recurring_ical_events/__init__.py",
	} {
		if _, err := os.Stat(filepath.Join(root, path)); err != nil {
			t.Fatal(err)
		}
	}
	for _, path := range []string{"browsers", "playwright", "greenlet", "embedded_macos.py"} {
		if _, err := os.Stat(filepath.Join(root, path)); !os.IsNotExist(err) {
			t.Fatalf("Windows 应用应排除 %s，检查结果 %v", path, err)
		}
	}
	second, err := install(base, "first", bytes.NewReader(payload), int64(len(payload)))
	if err != nil || second != root {
		t.Fatalf("再次打开失败 %v", err)
	}
}
