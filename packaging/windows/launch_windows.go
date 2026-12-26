package main

import (
	_ "embed"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"unsafe"
)

//go:embed bundle.zip
var bundle string

var bundleID string

func launch(check bool) error {
	base, err := os.UserCacheDir()
	if err != nil {
		return err
	}
	root, err := install(filepath.Join(base, "THU-Days"), bundleID, strings.NewReader(bundle), int64(len(bundle)))
	if err != nil {
		return fmt.Errorf("无法准备程序文件。请检查磁盘空间和文件夹权限。\n\n%w", err)
	}
	launcher, err := os.Executable()
	if err != nil {
		return err
	}
	cmd := exec.Command(filepath.Join(root, "pythonw.exe"), "-B", "-X", "utf8", "desktop_main.py")
	cmd.Env = append(os.Environ(), "THU_DAYS_LAUNCHER="+launcher)
	if check {
		cmd.Args = append(cmd.Args, "--check")
		cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	}
	cmd.Dir = root
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			return fmt.Errorf("程序异常退出。如果窗口未能打开，请检查 Microsoft Edge WebView2 运行时和 .NET Framework 4.6.2 或更高版本。\n\n%w", err)
		}
		return fmt.Errorf("无法启动 pythonw.exe，请检查程序文件和运行权限。\n\n%w", err)
	}
	return nil
}

func run(check bool) error {
	// 首次启动期间重复双击也只准备一次程序文件。
	name, err := syscall.UTF16PtrFromString(`Local\THU-Days`)
	if err != nil {
		return err
	}
	mutex, _, result := syscall.NewLazyDLL("kernel32.dll").NewProc("CreateMutexW").Call(
		0, 0, uintptr(unsafe.Pointer(name)))
	if mutex == 0 {
		return result
	}
	defer syscall.CloseHandle(syscall.Handle(mutex))
	if errors.Is(result, syscall.ERROR_ALREADY_EXISTS) {
		return errors.New("THU-Days 已经打开或正在启动，请稍候或切换到原来的窗口。")
	}
	return launch(check)
}

func main() {
	check := slices.Contains(os.Args[1:], "--check")
	if err := run(check); err != nil {
		if check {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		message, _ := syscall.UTF16PtrFromString(err.Error())
		title, _ := syscall.UTF16PtrFromString("清华园里的一年 · THU-Days")
		syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(
			0, uintptr(unsafe.Pointer(message)), uintptr(unsafe.Pointer(title)), 0x30)
		os.Exit(1)
	}
}
