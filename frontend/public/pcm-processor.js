class PcmCaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.targetRate = (options.processorOptions && options.processorOptions.targetSampleRate) || 16000;
    this.frameSamples = Math.floor((this.targetRate * 20) / 1000);
    this.buffer = [];
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;
    const channel = input[0];
    const ratio = sampleRate / this.targetRate;
    let sumSq = 0;

    for (let i = 0; i < channel.length; i++) {
      sumSq += channel[i] * channel[i];
    }
    const rms = Math.sqrt(sumSq / Math.max(1, channel.length));

    for (let pos = 0; pos < channel.length; pos += ratio) {
      const sample = Math.max(-1, Math.min(1, channel[Math.floor(pos)]));
      this.buffer.push(sample < 0 ? sample * 0x8000 : sample * 0x7fff);
      if (this.buffer.length >= this.frameSamples) {
        const pcm16 = new Int16Array(this.buffer.splice(0, this.frameSamples));
        this.port.postMessage({ pcm16: pcm16.buffer, rms }, [pcm16.buffer]);
      }
    }
    return true;
  }
}

registerProcessor("pcm-capture-processor", PcmCaptureProcessor);
