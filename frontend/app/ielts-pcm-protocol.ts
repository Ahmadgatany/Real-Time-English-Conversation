export type IELTSPcmProtocolError = "stream_id_mismatch" | "invalid_chunk_sequence" | "missing_final_chunk";

export function getIELTSPcmChunkError(
  streamId: number | undefined,
  expectedStreamId: number | null,
  sequence: number | undefined,
  expectedSequence: number,
  hasPendingChunk: boolean,
): IELTSPcmProtocolError | null {
  if (streamId !== expectedStreamId) return "stream_id_mismatch";
  if (sequence !== expectedSequence || hasPendingChunk) return "invalid_chunk_sequence";
  return null;
}

export function getIELTSPcmEndError(
  streamId: number | undefined,
  expectedStreamId: number | null,
  chunkCount: number | undefined,
  receivedChunkCount: number,
  hasPendingChunk: boolean,
): IELTSPcmProtocolError | null {
  if (streamId !== expectedStreamId) return "stream_id_mismatch";
  if (hasPendingChunk || chunkCount !== receivedChunkCount) return "missing_final_chunk";
  return null;
}

export function getIELTSPromptRecovery(
  activePromptId: string | null,
  failedPromptId: string | null,
  message: string,
): { promptId: string; message: string } | null {
  if (!activePromptId || (failedPromptId !== null && failedPromptId !== activePromptId)) return null;
  return { promptId: activePromptId, message };
}
