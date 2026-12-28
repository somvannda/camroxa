/** Software MP3 decoder (mpg123 in WebAssembly); see mp3-software-decode.ts. */
declare const MPEGDecoder: new (options?: object) => {
  ready: Promise<void>;
  decode: (data: Uint8Array) => {
    channelData: Float32Array[];
    samplesDecoded: number;
    sampleRate: number;
  };
  free: () => void;
};
export default MPEGDecoder;
