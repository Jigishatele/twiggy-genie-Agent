import { useRef, useState } from 'react';

const Recognition = (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition;
export const canListen = Boolean(Recognition);

export function speak(text: string) {
  speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text.replaceAll('₹', 'rupees ').replace(/\((yes|haan) \/ \w+\)/g, '').replaceAll('×', ''));
  utterance.lang = 'en-IN';
  utterance.voice = speechSynthesis.getVoices().find((voice) => voice.lang === 'en-IN') ?? null;
  speechSynthesis.speak(utterance);
}

/** Speech in, through the browser's own recogniser. onFinal gets the finished sentence. */
export function useListening(onFinal: (text: string) => void) {
  const [heard, setHeard] = useState<string | null>(null);
  const [problem, setProblem] = useState('');
  const active = useRef<any>(null);

  const toggle = () => {
    if (active.current) return active.current.stop();
    speechSynthesis.cancel();
    setProblem('');
    const recognition = new Recognition();
    active.current = recognition;
    recognition.lang = 'en-IN'; // also copes with Hinglish, written in Latin letters
    recognition.interimResults = true;
    let text = '';
    recognition.onresult = (event: any) => {
      text = [...event.results].map((result: any) => result[0].transcript).join('');
      setHeard(text);
    };
    recognition.onerror = (event: any) => {
      if (event.error === 'not-allowed') setProblem('Allow the microphone for this site to order by voice.');
      else if (event.error === 'no-speech') setProblem('I heard nothing. Check that your microphone is not muted or set very low, then tap the mic again.');
      else if (event.error !== 'aborted') setProblem('Voice input failed. You can type instead.');
    };
    recognition.onend = () => {
      active.current = null;
      setHeard(null);
      if (text.trim()) onFinal(text.trim());
    };
    setHeard('');
    recognition.start();
  };
  return { heard, problem, toggle };
}
