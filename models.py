"""Trails model definitions for the word-drift lexical-change ontology.

Each class is registered as a Trails @node_type (the ORM layer) and
additionally annotated with a @shape (the SHACL layer) so that the
framework can validate instances on write and export constraints as
SHACL Turtle.

Status: schema declaration only.  ``@node_type`` mints its class IRI from
the project name (``trails://word-drift/Word``), while the dataset loaded
from Turtle uses the ontology IRIs (``drift:Word``).  The two do not meet:
``Word.where(...)``, the adapter's ``/graphql`` types and the ``@shape``
checks therefore see none of the loaded data, and nothing in ``app.py``
reads through these models.  The dataset is checked against the SHACL
files in ``shapes/`` instead (``make validate``).  The models become live
once Trails can bind a node type to an existing class IRI.

Namespaces
----------
drift   https://w3id.org/word-drift/ontology#
ontolex http://www.w3.org/ns/lemon/ontolex#
skos    http://www.w3.org/2004/02/skos/core#
rdfs    http://www.w3.org/2000/01/rdf-schema#
dct     http://purl.org/dc/terms/
time    http://www.w3.org/2006/time#
"""
from __future__ import annotations

import os
import sys

# Trails is normally pip-installed (the Dockerfile does this via the SDK
# migration that landed in 75b502d). The legacy sibling-checkout sys.path
# shim is only useful for the rare case where a developer wants to point
# at a non-installed local clone WITHOUT running ``pip install -e``. Gate
# it behind ``WD_DEV_USE_SIBLING_TRAILS=1`` so production never touches
# it. Prefer ``pip install -e ../framework.trails/python`` in dev too.
if os.environ.get("WD_DEV_USE_SIBLING_TRAILS", "").strip() in {"1", "true", "yes", "on"}:
    _TRAILS_SRC = os.environ.get(
        "TRAILS_SRC",
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "framework.trails", "python", "src",
        ),
    )
    if os.path.isdir(_TRAILS_SRC) and _TRAILS_SRC not in sys.path:
        sys.path.insert(0, _TRAILS_SRC)

from trails.sdk import node_type, shape, predicate, Model  # noqa: E402

# ---------------------------------------------------------------------------
# Namespace constants (used as prefix strings in predicate IRIs)
# ---------------------------------------------------------------------------

_DRIFT = "https://w3id.org/word-drift/ontology#"
_ONTOLEX = "http://www.w3.org/ns/lemon/ontolex#"
_SKOS = "http://www.w3.org/2004/02/skos/core#"
_RDFS = "http://www.w3.org/2000/01/rdf-schema#"
_DCT = "http://purl.org/dc/terms/"
_TIME = "http://www.w3.org/2006/time#"
_XSD = "http://www.w3.org/2001/XMLSchema#"
_OWL = "http://www.w3.org/2002/07/owl#"


# ---------------------------------------------------------------------------
# drift:Word
# A lexical entry under study (subClassOf ontolex:LexicalEntry).
# ---------------------------------------------------------------------------

@node_type(
    "Word",
    fields={
        "written_form": str,
        "language": str | None,
    },
    extends=[f"{_ONTOLEX}LexicalEntry"],
)
class Word:
    """A lexical entry whose meaning is being studied over time.

    ``written_form`` is the orthographic surface form (e.g. "Querdenker").
    ``language`` is a BCP-47 language tag (e.g. "de", "en"), optional.
    """


@shape(iri=f"{_DRIFT}WordShape")
class WordShape:
    """SHACL shape for drift:Word.

    Enforces that every Word carries exactly one writtenForm string.
    Language is optional (may be absent for reconstructed proto-forms).
    """

    written_form: str = predicate(
        f"{_DRIFT}writtenForm",
        required=True,
        many=False,
        min_length=1,
    )
    language: str | None = predicate(
        f"{_DRIFT}language",
        required=False,
        many=False,
    )


# ---------------------------------------------------------------------------
# drift:Sense
# A distinguishable meaning of a Word (subClassOf ontolex:LexicalSense).
# ---------------------------------------------------------------------------

@node_type(
    "Sense",
    fields={
        "gloss_en": str | None,
        "connotation": str | None,
        "connotation_id": str | None,
        "first_attested": int | None,
        "attested_interval_start": int | None,
        "attested_interval_end": int | None,
    },
    extends=[f"{_ONTOLEX}LexicalSense"],
)
class Sense:
    """A distinguishable meaning of a word; the unit that drifts.

    ``gloss_en`` is the English human-readable definition.
    ``connotation`` is the prefLabel of the connotation concept
        (positive / neutral / negative).
    ``connotation_id`` is the full IRI of the connotation concept.
    ``first_attested`` is the earliest year in which the sense is
        documented.
    ``attested_interval_start`` / ``attested_interval_end`` are the
        begin/end years of the attested interval when a span is known.
    """


@shape(iri=f"{_DRIFT}SenseShape")
class SenseShape:
    """SHACL shape for drift:Sense.

    All fields are optional at the SHACL level; a minimal sense carries
    at least a gloss, but benchmark/detection data may have none.
    """

    gloss_en: str | None = predicate(
        f"{_DRIFT}gloss",
        required=False,
        many=False,
    )
    connotation: str | None = predicate(
        f"{_DRIFT}connotation",
        required=False,
        many=False,
    )
    first_attested: int | None = predicate(
        f"{_DRIFT}firstAttested",
        required=False,
        many=False,
        min_value=1000,
        max_value=2100,
    )


# ---------------------------------------------------------------------------
# drift:DriftEvent
# A reified semantic-change episode affecting one word.
# ---------------------------------------------------------------------------

@node_type(
    "DriftEvent",
    fields={
        "affects_word": str,
        "sense_from_id": str | None,
        "sense_to_id": str | None,
        "drift_type_label": str | None,
        "drift_type_ids": list[str],
        "year": int | None,
        "year_end": int | None,
        "confidence": float | None,
        "trigger_ids": list[str],
    },
)
class DriftEvent:
    """A reified semantic-change episode.

    ``affects_word`` is the IRI of the word whose meaning shifted.
    ``sense_from_id`` / ``sense_to_id`` are IRIs of the pre/post senses.
    ``drift_type_label`` is a comma-joined human-readable label for the
        drift type(s) from drift:DriftTypeScheme.
    ``drift_type_ids`` are the full IRIs of all drift-type concepts.
    ``year`` / ``year_end`` are the approximate year span of the shift.
    ``confidence`` is from a CausalHypothesis (0.0–1.0), if present.
    ``trigger_ids`` are the IRIs of associated TriggerEvent nodes
        (reached via drift:CausalHypothesis).
    """


@shape(iri=f"{_DRIFT}DriftEventShape")
class DriftEventShape:
    """SHACL shape for drift:DriftEvent.

    ``affects_word`` is the only mandatory field; every other field
    is evidence-dependent and may be absent for detection-grade data.
    """

    affects_word: str = predicate(
        f"{_DRIFT}affectsWord",
        required=True,
        many=False,
    )
    year: int | None = predicate(
        f"{_DRIFT}driftYear",
        required=False,
        many=False,
        min_value=1000,
        max_value=2100,
    )
    confidence: float | None = predicate(
        f"{_DRIFT}confidence",
        required=False,
        many=False,
        min_value=0.0,
        max_value=1.0,
    )


# ---------------------------------------------------------------------------
# drift:TriggerEvent
# A datable real-world event proposed as the cause of a semantic shift.
# ---------------------------------------------------------------------------

@node_type(
    "TriggerEvent",
    fields={
        "label": str,
        "event_date": int | None,
        "category": str | None,
        "wikidata_same_as": str | None,
        "description": str | None,
    },
    extends=["http://www.w3.org/ns/prov#Activity"],
)
class TriggerEvent:
    """A real-world event linked to one or more drift events.

    ``label`` is the English human-readable label.
    ``event_date`` is the onset year (coarse anchor).
    ``category`` is the prefLabel of the trigger-category concept
        (political / pandemic / technological / cultural / media /
        commercial).
    ``wikidata_same_as`` is the Wikidata Q-IRI, if known.
    ``description`` is a longer DCT description, optional.
    """


@shape(iri=f"{_DRIFT}TriggerEventShape")
class TriggerEventShape:
    """SHACL shape for drift:TriggerEvent.

    Requires a human-readable label; all other fields are optional.
    """

    label: str = predicate(
        f"{_RDFS}label",
        required=True,
        many=False,
        min_length=1,
    )
    event_date: int | None = predicate(
        f"{_DRIFT}eventDate",
        required=False,
        many=False,
        min_value=1000,
        max_value=2100,
    )
    category: str | None = predicate(
        f"{_DRIFT}triggerCategory",
        required=False,
        many=False,
    )


# ---------------------------------------------------------------------------
# drift:CausalHypothesis
# An evidence-bearing, confidence-graded claim linking a DriftEvent
# to a TriggerEvent (ADR-0004 — causation is never asserted directly).
# ---------------------------------------------------------------------------

@node_type(
    "CausalHypothesis",
    fields={
        "about_drift": str,
        "proposed_trigger": str,
        "evidence_types": list[str],
        "confidence": float | None,
    },
    extends=["http://www.w3.org/ns/prov#Entity"],
)
class CausalHypothesis:
    """An evidenced causal claim (ADR-0004).

    ``about_drift`` is the IRI of the DriftEvent this hypothesis explains.
    ``proposed_trigger`` is the IRI of the proposed TriggerEvent.
    ``evidence_types`` are IRIs of drift:EvidenceTypeScheme concepts.
    ``confidence`` is a graded value in [0.0, 1.0].
    """


@shape(iri=f"{_DRIFT}CausalHypothesisShape")
class CausalHypothesisShape:
    """SHACL shape for drift:CausalHypothesis.

    Both aboutDrift and proposedTrigger are mandatory (functional in OWL).
    """

    about_drift: str = predicate(
        f"{_DRIFT}aboutDrift",
        required=True,
        many=False,
    )
    proposed_trigger: str = predicate(
        f"{_DRIFT}proposedTrigger",
        required=True,
        many=False,
    )
    confidence: float | None = predicate(
        f"{_DRIFT}confidence",
        required=False,
        many=False,
        min_value=0.0,
        max_value=1.0,
    )


# ---------------------------------------------------------------------------
# drift:FrequencyObservation
# A single (year, value) corpus-frequency measurement for a word/sense.
# ---------------------------------------------------------------------------

@node_type(
    "FrequencyObservation",
    fields={
        "of_word": str,
        "observed_year": int,
        "relative_frequency": float,
    },
)
class FrequencyObservation:
    """A per-year corpus-frequency measurement.

    ``of_word`` is the IRI of the measured drift:Word.
    ``observed_year`` is the observation year (xsd:gYear integer).
    ``relative_frequency`` is the relative frequency (per-million tokens,
        or similar normalisation; the exact scale is corpus-specific).
    """


@shape(iri=f"{_DRIFT}FrequencyObservationShape")
class FrequencyObservationShape:
    """SHACL shape for drift:FrequencyObservation.

    All three fields are mandatory: a headless observation is useless.
    """

    of_word: str = predicate(
        f"{_DRIFT}ofWord",
        required=True,
        many=False,
    )
    observed_year: int = predicate(
        f"{_DRIFT}observedYear",
        required=True,
        many=False,
        min_value=1000,
        max_value=2100,
    )
    relative_frequency: float = predicate(
        f"{_DRIFT}relativeFrequency",
        required=True,
        many=False,
        min_value=0.0,
    )


# ===========================================================================
# 3.0 — Multi-group semantics (modules 08-12 in ontology/)
# All classes below are ADDITIVE; 2.x records stay valid.
# ===========================================================================


# ---------------------------------------------------------------------------
# drift:Group  (ontology/08-group.ttl)
# An attributor of meaning (descriptive, not evaluative).
# ---------------------------------------------------------------------------

@node_type(
    "Group",
    fields={
        "label": str,
        "group_kind": str | None,
        "group_kind_id": str | None,
    },
)
class Group:
    """An attributor of meaning. Abstract; see drift:Community for the
    concretely-addressable subclass.

    ``label`` is the human-readable name.
    ``group_kind`` is the prefLabel of the GroupKindScheme concept
        (political / professional / generational / platform-native /
        subcultural / geographic / institutional / media ecosystem).
    ``group_kind_id`` is the full IRI of the kind concept.
    """


@shape(iri=f"{_DRIFT}GroupShape")
class GroupShape:
    """SHACL shape for drift:Group: requires a label."""

    label: str = predicate(
        f"{_RDFS}label",
        required=True,
        many=False,
        min_length=1,
    )
    group_kind: str | None = predicate(
        f"{_DRIFT}groupKind",
        required=False,
        many=False,
    )


# ---------------------------------------------------------------------------
# drift:Community  (subclass of drift:Group)
# A concretely identifiable population of speakers.
# ---------------------------------------------------------------------------

@node_type(
    "Community",
    fields={
        "label": str,
        "community_handle": str | None,
        "group_kind": str | None,
    },
    extends=[f"{_DRIFT}Group"],
)
class Community:
    """A bounded, addressable population of speakers (subreddit, party,
    forum, subculture).

    ``community_handle`` is the canonical handle (e.g. ``r/de``,
    ``@SPDde``, ``bundestag.afd``). Pair with drift:onPlatform from
    module 09 when the handle is platform-specific.
    """


@shape(iri=f"{_DRIFT}CommunityShape")
class CommunityShape:
    """SHACL shape for drift:Community: requires a label.

    Handle is optional at SHACL level because some Communities (e.g.
    historical academic schools) have no platform handle.
    """

    label: str = predicate(
        f"{_RDFS}label",
        required=True,
        many=False,
        min_length=1,
    )


# ---------------------------------------------------------------------------
# drift:MeaningAttribution  (ontology/08-group.ttl)
# Reified join: (word, sense, group, time, evidence).
# Implements ADR-0002 (distribution, not winner): the KG stores
# every attribution; "dominant meaning" is computed at query time.
# ---------------------------------------------------------------------------

@node_type(
    "MeaningAttribution",
    fields={
        "attributes_word": str,
        "attributes_sense": str,
        "by_group": str,
        "at_year": int | None,
        "at_year_end": int | None,
        "attribution_weight": float | None,
        "in_corpus_context": str | None,
        "in_register_id": str | None,
        "in_region": str | None,
        "on_platform": str | None,
    },
    extends=["http://www.w3.org/ns/prov#Entity"],
)
class MeaningAttribution:
    """A reified claim that a Group reads a specific Word in a specific
    Sense at a specific time, with declared evidence.

    Mandatory: word, sense, group. Time and evidence are required by the
    SHACL shape but the Python field is nullable to allow staged ingest.

    ``attribution_weight`` is in [0,1]; NOT a probability that the sense
    is "correct" — a relative weight for distribution-level metrics
    (entropy, fragmentation, divergence). Computed at ingest from the
    underlying evidence; recomputed if evidence changes.
    """


@shape(iri=f"{_DRIFT}MeaningAttributionShape")
class MeaningAttributionShape:
    """SHACL shape for drift:MeaningAttribution.

    Required: attributesWord, attributesSense, byGroup, atYear, AND
    drift:hasEvidence (declared in the TTL shape, not enforced here
    because evidence is a heterogeneous union of sources/spans/models).
    """

    attributes_word: str = predicate(
        f"{_DRIFT}attributesWord",
        required=True,
        many=False,
    )
    attributes_sense: str = predicate(
        f"{_DRIFT}attributesSense",
        required=True,
        many=False,
    )
    by_group: str = predicate(
        f"{_DRIFT}byGroup",
        required=True,
        many=False,
    )
    at_year: int | None = predicate(
        f"{_DRIFT}atYear",
        required=False,
        many=False,
        min_value=1000,
        max_value=2100,
    )
    attribution_weight: float | None = predicate(
        f"{_DRIFT}attributionWeight",
        required=False,
        many=False,
        min_value=0.0,
        max_value=1.0,
    )


# ---------------------------------------------------------------------------
# drift:Region (ontology/12-geography.ttl, M5)
# Identity vocabulary deferred to ADR-0007; M5 uses Wikidata QIDs as the
# canonical pivot via owl:sameAs, but the IRI is opaque at this layer.
# ---------------------------------------------------------------------------

@node_type(
    "Region",
    fields={
        "label": str,
        "granularity": str | None,
        "lat": float | None,
        "lon": float | None,
        "wikidata_same_as": str | None,
    },
)
class Region:
    """A geographic area for which language attributions are recorded.

    Granularity is intentionally opaque at the model level: a Region MAY
    be a country, a state, a metropolitan area, or a dialect region. M5
    uses the smallest granularity that fits the evidence.

    ``lat`` and ``lon`` are optional centroid coordinates (decimal degrees)
    used for proportional-symbol rendering on the explore-tab map; they
    are presentation-grade, not gazetteer-grade.
    """


@shape(iri=f"{_DRIFT}RegionShape")
class RegionShape:
    """SHACL shape for drift:Region: requires a label."""

    label: str = predicate(
        f"{_RDFS}label",
        required=True,
        many=False,
        min_length=1,
    )


# ---------------------------------------------------------------------------
# 3.0 — Platform / CorpusContext / Register (ontology/09-platform-context.ttl, M6)
# ---------------------------------------------------------------------------

@node_type(
    "Platform",
    fields={
        "label": str,
        "platform_kind": str | None,
    },
)
class Platform:
    """A socio-technical system that hosts language production."""


@shape(iri=f"{_DRIFT}PlatformShape")
class PlatformShape:
    """SHACL shape for drift:Platform: requires a label."""

    label: str = predicate(
        f"{_RDFS}label",
        required=True,
        many=False,
        min_length=1,
    )


@node_type(
    "CorpusContext",
    fields={
        "label": str,
        "corpus_handle": str | None,
        "on_platform": str | None,
    },
)
class CorpusContext:
    """A bounded, addressable slice of a Platform."""


@shape(iri=f"{_DRIFT}CorpusContextShape")
class CorpusContextShape:
    label: str = predicate(
        f"{_RDFS}label",
        required=True,
        many=False,
        min_length=1,
    )


@node_type(
    "Register",
    fields={
        "label": str,
        "register_label": str | None,
    },
)
class Register:
    """The mode of speech independent of Platform: casual, formal,
    academic, ironic, official, in-group-coded.
    """


@shape(iri=f"{_DRIFT}RegisterShape")
class RegisterShape:
    label: str = predicate(
        f"{_RDFS}label",
        required=True,
        many=False,
        min_length=1,
    )


# ---------------------------------------------------------------------------
# 3.0 — EmotionalFraming (ontology/10-emotion.ttl, M7)
# Reified, evidenced annotation of the affective loading under which a
# specific MeaningAttribution was made. NEVER attached to a Sense.
# ---------------------------------------------------------------------------

@node_type(
    "EmotionalFraming",
    fields={
        "frames_attribution": str,
        "valence": float | None,
        "arousal": float | None,
        "loading": float | None,
        "framing_type": str | None,
    },
    extends=["http://www.w3.org/ns/prov#Entity"],
)
class EmotionalFraming:
    """An evidenced affective annotation of one MeaningAttribution.

    ``valence`` ∈ [-1, +1]; ``arousal`` ∈ [0, 1]; ``loading`` ∈ [0, 1]
    (confidence in the valence judgement, distinct from arousal).
    ``framing_type`` is the prefLabel of one drift:FramingTypeScheme
    concept (neutral / hostile / admiring / ironic / clinical / …).
    """


@shape(iri=f"{_DRIFT}EmotionalFramingShape")
class EmotionalFramingShape:
    frames_attribution: str = predicate(
        f"{_DRIFT}framesAttribution",
        required=True,
        many=False,
    )
    valence: float | None = predicate(
        f"{_DRIFT}valence",
        required=False,
        many=False,
        min_value=-1.0,
        max_value=1.0,
    )
    arousal: float | None = predicate(
        f"{_DRIFT}arousal",
        required=False,
        many=False,
        min_value=0.0,
        max_value=1.0,
    )
    loading: float | None = predicate(
        f"{_DRIFT}loading",
        required=False,
        many=False,
        min_value=0.0,
        max_value=1.0,
    )


# ---------------------------------------------------------------------------
# 3.0 — Memetic mutation hierarchy (ontology/11-memetic.ttl, M8)
# Subclasses of drift:DriftEvent so all 2.x machinery keeps working.
# ---------------------------------------------------------------------------

@node_type(
    "MemeticMutation",
    fields={
        "affects_word": str,
        "sense_from_id": str | None,
        "sense_to_id": str | None,
        "drift_type_label": str | None,
        "drift_type_ids": list[str],
        "year": int | None,
        "year_end": int | None,
        "origin_platform": str | None,
        "source_artefact": str | None,
        "amplification_signal": str | None,
    },
    extends=[f"{_DRIFT}DriftEvent"],
)
class MemeticMutation:
    """A drift event whose mechanism is platform-mediated cultural
    transmission rather than gradual semantic shift.
    """


@node_type(
    "IronicAppropriation",
    fields={
        "affects_word": str,
        "sense_from_id": str | None,
        "sense_to_id": str | None,
        "year": int | None,
        "origin_platform": str | None,
    },
    extends=[f"{_DRIFT}MemeticMutation"],
)
class IronicAppropriation:
    """Out-group mocking re-use of a term."""


@node_type(
    "CopypastaCrystallisation",
    fields={
        "affects_word": str,
        "sense_to_id": str | None,
        "year": int | None,
        "source_artefact": str | None,
    },
    extends=[f"{_DRIFT}MemeticMutation"],
)
class CopypastaCrystallisation:
    """A word or phrase locks into a fixed template-form whose reuse IS
    the meaning.
    """


@node_type(
    "SignallingCollapse",
    fields={
        "affects_word": str,
        "year": int | None,
        "propagation_path": list[str],
    },
    extends=[f"{_DRIFT}MemeticMutation"],
)
class SignallingCollapse:
    """An in-group signal escapes its origin community and loses its
    discriminative function.
    """
