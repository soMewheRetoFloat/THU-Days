package main

import (
	"bytes"
	"log"
	"os"

	"github.com/tc-hib/winres"
)

func main() {
	data, err := os.ReadFile(os.Args[1])
	if err != nil {
		log.Fatal(err)
	}
	icon, err := winres.LoadICO(bytes.NewReader(data))
	if err != nil {
		log.Fatal(err)
	}
	var resources winres.ResourceSet
	if err := resources.SetIcon(winres.ID(1), icon); err != nil {
		log.Fatal(err)
	}
	var object bytes.Buffer
	if err := resources.WriteObject(&object, winres.ArchAMD64); err != nil {
		log.Fatal(err)
	}
	if err := os.WriteFile("icon_windows_amd64.syso", object.Bytes(), 0644); err != nil {
		log.Fatal(err)
	}
}
