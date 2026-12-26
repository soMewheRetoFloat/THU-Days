package main

import (
	"archive/zip"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

var versionDir = regexp.MustCompile(`^[0-9a-fA-F]{20}$`)

func cleanCache(base, id string) {
	entries, err := os.ReadDir(base)
	if err != nil {
		return
	}
	for _, entry := range entries {
		name := entry.Name()
		if !entry.IsDir() || strings.EqualFold(name, id) {
			continue
		}
		if versionDir.MatchString(name) || strings.HasPrefix(name, "setup-") {
			// 旧版仍被占用时，留到下次启动清理。
			_ = os.RemoveAll(filepath.Join(base, name))
		}
	}
}

// 首次打开时将完整的程序解压到用户目录，后续启动复用同一版本。
func install(base, id string, data io.ReaderAt, size int64) (string, error) {
	target := filepath.Join(base, id)
	if info, err := os.Lstat(target); err == nil {
		if !info.IsDir() {
			return "", fmt.Errorf("程序缓存路径不是目录 %q", target)
		}
		cleanCache(base, id)
		return target, nil
	} else if !os.IsNotExist(err) {
		return "", err
	}
	if err := os.MkdirAll(base, 0700); err != nil {
		return "", err
	}
	stage, err := os.MkdirTemp(base, "setup-")
	if err != nil {
		return "", err
	}
	defer os.RemoveAll(stage)
	reader, err := zip.NewReader(data, size)
	if err != nil {
		return "", err
	}
	for _, file := range reader.File {
		if err := extract(stage, file); err != nil {
			return "", err
		}
	}
	if err := os.Rename(stage, target); err != nil {
		return "", err
	}
	cleanCache(base, id)
	return target, nil
}

func extract(root string, file *zip.File) error {
	name := filepath.FromSlash(file.Name)
	if !file.Mode().IsRegular() || !filepath.IsLocal(name) {
		return fmt.Errorf("程序文件无效 %q", file.Name)
	}
	path := filepath.Join(root, name)
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	source, err := file.Open()
	if err != nil {
		return err
	}
	defer source.Close()
	dest, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	if _, err := io.Copy(dest, source); err != nil {
		dest.Close()
		return err
	}
	return dest.Close()
}
