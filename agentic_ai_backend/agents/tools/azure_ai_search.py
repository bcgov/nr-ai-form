import inspect
import logging
from azure.core.credentials import AzureKeyCredential
from azure.search.documents import SearchClient

from agent_framework import tool
from utils.tenantsettings import AZURE_SEARCH_API_KEY_ENV, AZURE_SEARCH_ENDPOINT_ENV, environment_setting, setting_from_client_config

logger = logging.getLogger(__name__)


def _parse_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).lower() == "true"


@tool(
    name="azure_ai_search",
    description="Retrieves information related with Permit Applications using Azure AI Search",
)
def azure_ai_search(query: str, client_settings: dict) -> str:
    """Retrieves information related with BC government permit application."""
    log_tag = "[AI Search]"
    try:
        endpoint = environment_setting(AZURE_SEARCH_ENDPOINT_ENV, required=True)
        key = environment_setting(AZURE_SEARCH_API_KEY_ENV, required=True)
        index_name = setting_from_client_config(client_settings, "azureSearchIndexName", required=True)

        top_value = int(setting_from_client_config(client_settings, "azureSearchTop", default=3))
        trim_length = int(setting_from_client_config(client_settings, "azureSearchTrimLength", default=500))
        enable_trimming = _parse_bool(setting_from_client_config(client_settings, "azureSearchEnableTrimming", default="true"), True)
        include_total_count = _parse_bool(setting_from_client_config(client_settings, "azureSearchIncludeTotalCount", default="true"), True)
        query_type = setting_from_client_config(client_settings, "azureSearchQueryType", default="semantic")
        semantic_configuration = setting_from_client_config(client_settings, "azureSearchSemanticConfiguration", default="semanticconfig")
        query_caption = setting_from_client_config(client_settings, "azureSearchQueryCaption", default="extractive")
        query_answer = setting_from_client_config(client_settings, "azureSearchQueryAnswer", default="extractive")
        query_answer_count = int(setting_from_client_config(client_settings, "azureSearchQueryAnswerCount", default=3))
        query_language = setting_from_client_config(client_settings, "azureSearchQueryLanguage", default="en-us")
        # Semantic reranker score cutoff (0-4). Results scoring below it are treated
        # as "no match", so weak, merely related chunks never reach the model.
        # 0 (default) keeps every result, i.e. the previous behaviour.
        min_reranker_score = float(setting_from_client_config(client_settings, "azureSearchMinRerankerScore", default=0) or 0)

        if not endpoint or not key or not index_name:
            raise ValueError("Azure AI Search is not configured: endpoint, api key, and index name are required.")

        credential = AzureKeyCredential(key)
        client = SearchClient(endpoint=endpoint, index_name=index_name, credential=credential)

        search_kwargs = {
            "include_total_count": include_total_count,
            "top": top_value,
            "query_type": query_type,
            "semantic_configuration_name": semantic_configuration,
            "query_caption": query_caption,
            "query_answer": query_answer,
            "query_answer_count": query_answer_count,
        }

        # Older azure-search-documents builds do not expose query_language.
        if "query_language" in inspect.signature(client.search).parameters:
            search_kwargs["query_language"] = query_language

        query = query.strip().replace(" + ", " ")
        print(f"{log_tag} Executing Azure AI Search with query: '{query}' ")
        results = client.search(
            search_text=query,
            **search_kwargs,
        )

        total_count = results.get_count() if include_total_count else None
        semantic_answers = results.get_answers()

        # Collect the matching documents first. The "Total count" line must not
        # count as a result on its own: when no document is kept, the tool has to
        # say "No results found." so the agent's "Not found" rule applies.
        document_output = []
        kept, dropped = 0, 0
        cutoff_label = min_reranker_score if min_reranker_score > 0 else "off"
        print(f"{log_tag} query='{query}' | total count={total_count} | reranker cutoff={cutoff_label}")
        for rank, result in enumerate(results, start=1):
            score = result.get("@search.reranker_score")
            search_score = result.get("@search.score")
            content = result.get("content") or result.get("text") or result.get("chunk") or str(result)
            # Best-effort document name for the log; index field names vary by tenant.
            doc_name = (
                result.get("title")
                or result.get("metadata_storage_name")
                or result.get("source")
                or result.get("parent_id")
                or ""
            )
            snippet = " ".join(str(content).split())[:120]
            if min_reranker_score > 0 and (score is None or score < min_reranker_score):
                dropped += 1
                reason = "no reranker score" if score is None else f"score {score:.2f} < cutoff {min_reranker_score}"
                print(f"{log_tag} #{rank} DROPPED ({reason}) | search score={search_score} | doc='{doc_name}' | '{snippet}...'")
                continue
            kept += 1
            score_text = "n/a" if score is None else f"{score:.2f}"
            print(f"{log_tag} #{rank} KEPT | reranker score={score_text} | search score={search_score} | doc='{doc_name}' | '{snippet}...'")
            captions = result.get("@search.captions") or []

            for caption in captions:
                caption_text = getattr(caption, "text", None) if not isinstance(caption, dict) else caption.get("text")
                if caption_text:
                    document_output.append(f"Caption: {caption_text}")

            if enable_trimming:
                document_output.append(f"Content: {str(content)[:trim_length]}...")
            else:
                document_output.append(f"Content: {str(content)}")

        print(f"{log_tag} summary: kept {kept}, dropped {dropped}, cutoff={cutoff_label}")

        if kept == 0:
            print(f"{log_tag} nothing kept -> returning 'No results found.'")
            return "No results found."

        if semantic_answers:
            for answer in semantic_answers:
                print(f"{log_tag} semantic answer | score={getattr(answer, 'score', None)} | '{' '.join(str(getattr(answer, 'text', '') or '').split())[:120]}...'")

        output = []
        if total_count is not None:
            output.append(f"Total count: {total_count}")
        if semantic_answers:
            for answer in semantic_answers:
                answer_text = getattr(answer, "text", None)
                if answer_text:
                    output.append(f"Answer: {answer_text}")
        output.extend(document_output)
        print(f"{log_tag} Azure AI Search Tool results: {output}")
        return "\n\n".join(output)
    except ValueError:
        raise
    except Exception as e:
        print(f"{log_tag} Error executing search: {e}")
        logger.warning("Azure AI Search query failed: %s", e)
        return f"Error executing search: {e}"
