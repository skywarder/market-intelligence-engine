from __future__ import annotations

import asyncio
import json
import logging

import boto3

from mie.settings import Settings

logger = logging.getLogger(__name__)


class BedrockEmbedder:
    """Generates text embeddings via Amazon Titan Embed V2 on Bedrock."""

    def __init__(self, settings: Settings) -> None:
        self._client = boto3.client(
            "bedrock-runtime",
            region_name=settings.aws_region,
        )
        self._model_id = settings.bedrock_embedding_model_id
        self._dimensions = settings.embedding_dimensions

    def embed_sync(self, text: str) -> list[float]:
        """Synchronously generate an embedding for *text*."""
        body = json.dumps({
            "inputText": text,
            "dimensions": self._dimensions,
            "normalize": True,
        })
        response = self._client.invoke_model(
            modelId=self._model_id,
            contentType="application/json",
            accept="application/json",
            body=body,
        )
        response_body = json.loads(response["body"].read())
        embedding: list[float] = response_body["embedding"]
        return embedding

    async def embed(self, text: str) -> list[float]:
        """Asynchronously generate an embedding for *text*."""
        return await asyncio.to_thread(self.embed_sync, text)
