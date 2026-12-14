"""Keyword and embedding pre-matching, followed by main-agent fallback."""

import asyncio

from configs import settings
from core.skills import Skill, SkillMatchResult
from core.skills.manager import SkillManager
from utils.embedding import cosine_similarity, get_embedding
from utils.logger import logger


class SkillMatcher:
    """Keyword and embedding pre-matching, with unmatched intent left to the main agent."""

    def __init__(self, skill_manager: SkillManager):
        self.skill_manager = skill_manager
        # Cache: skill_name -> embedding
        self._skill_embeddings: dict[str, list[float]] = {}

    async def match(
        self,
        user_input: str,
        user_id: str,
        skills: dict[str, Skill] | None = None,
    ) -> SkillMatchResult:
        """Pre-match user input against the available skill catalog.

        Try keyword triggers, then optional embedding similarity. Without a match,
        return an empty result and let the main model use its skill catalog.

        If *skills* is provided, uses that dict directly instead of
        reading from disk (avoids redundant I/O when the caller already
        loaded the skills catalog).
        """
        if skills is None:
            skills = await asyncio.to_thread(
                self.skill_manager.get_all_skills, user_id, include_references=False
            )
        if not skills:
            return SkillMatchResult()

        result = self._keyword_match(user_input, skills)
        if result.skill or not settings.SKILL_MATCH_EMBEDDING_ENABLED:
            return result
        return await self._embedding_match(user_input, skills)

    def _keyword_match(self, user_input: str, skills: dict[str, Skill]) -> SkillMatchResult:
        """Stage 1: Fast keyword-based trigger matching."""
        user_input_lower = user_input.lower()
        for skill in skills.values():
            for trigger in skill.triggers:
                if trigger.strip() and trigger.lower() in user_input_lower:
                    return SkillMatchResult(
                        skill=skill,
                        match_type="keyword",
                        confidence=1.0,
                    )
        return SkillMatchResult()

    async def _embedding_match(self, user_input: str, skills: dict[str, Skill]) -> SkillMatchResult:
        """Stage 2: Embedding-based semantic similarity matching."""
        try:
            input_embedding = await asyncio.to_thread(get_embedding, user_input)
        except Exception as e:
            logger.warning(f"Embedding match failed (input): {e}")
            return SkillMatchResult()

        best_skill = None
        best_score = 0.0

        for _name, skill in skills.items():
            skill_embedding = await self._get_skill_embedding(skill)
            if not skill_embedding:
                continue

            score = cosine_similarity(input_embedding, skill_embedding)
            if score > best_score:
                best_score = score
                best_skill = skill

        if best_skill and best_score >= settings.SKILL_MATCH_EMBEDDING_THRESHOLD:
            return SkillMatchResult(
                skill=best_skill,
                match_type="embedding",
                confidence=best_score,
            )
        return SkillMatchResult()

    async def _get_skill_embedding(self, skill: Skill) -> list[float] | None:
        """Get or compute embedding for a skill's description."""
        if skill.name in self._skill_embeddings:
            return self._skill_embeddings[skill.name]

        triggers = ", ".join(skill.triggers) if skill.triggers else ""
        text = f"{skill.name}: {skill.description} ({triggers})"
        try:
            embedding = await asyncio.to_thread(get_embedding, text)
            self._skill_embeddings[skill.name] = embedding
            return embedding
        except Exception as e:
            logger.warning(f"Failed to embed skill '{skill.name}': {e}")
            return None

    def invalidate_cache(self, skill_name: str = None):
        """Invalidate skill embedding cache."""
        if skill_name:
            self._skill_embeddings.pop(skill_name, None)
        else:
            self._skill_embeddings.clear()
