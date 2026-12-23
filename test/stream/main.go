// Command stream is the viewer of the local stream test. It subscribes to the
// robot camera and writes the received H.264 frames to a file.
package main

import (
	"log"
	"os"
	"strings"
	"time"

	"github.com/livekit/protocol/livekit"
	lksdk "github.com/livekit/server-sdk-go/v2"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media/h264writer"
)

const wantFrames = 35

func main() {
	tracks := make(chan *webrtc.TrackRemote, 1)
	callback := lksdk.NewRoomCallback()
	callback.OnTrackSubscribed = func(track *webrtc.TrackRemote, pub *lksdk.RemoteTrackPublication, rp *lksdk.RemoteParticipant) {
		if rp.Identity() != os.Getenv("LK_IDENTITY") || pub.Name() != os.Getenv("LK_TRACK_NAME") ||
			pub.Source() != livekit.TrackSource_CAMERA || !strings.EqualFold(track.Codec().MimeType, webrtc.MimeTypeH264) {
			log.Fatalf("unexpected track %q (%s) from %q", pub.Name(), track.Codec().MimeType, rp.Identity())
		}
		tracks <- track
	}

	room, err := lksdk.ConnectToRoomWithToken(os.Getenv("LK_URL"), os.Getenv("LK_TOKEN"), callback)
	if err != nil {
		log.Fatal(err)
	}
	defer room.Disconnect()
	log.Print("viewer connected")

	select {
	case track := <-tracks:
		if err := record(track, os.Getenv("OUTPUT")); err != nil {
			log.Fatal(err)
		}
	case <-time.After(25 * time.Second):
		log.Fatal("no track received")
	}
}

func record(track *webrtc.TrackRemote, path string) error {
	writer, err := h264writer.New(path)
	if err != nil {
		return err
	}
	if err := track.SetReadDeadline(time.Now().Add(20 * time.Second)); err != nil {
		return err
	}
	for frames := 0; frames < wantFrames; {
		packet, _, err := track.ReadRTP()
		if err != nil {
			return err
		}
		if len(packet.Payload) == 0 {
			continue
		}
		if err := writer.WriteRTP(packet); err != nil {
			return err
		}
		if packet.Marker {
			frames++
		}
	}
	return writer.Close()
}
