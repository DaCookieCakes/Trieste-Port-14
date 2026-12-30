using Content.Shared.Humanoid.Markings;
using Robust.Shared.Prototypes;
using Robust.Shared.Utility;

namespace Content.Shared._TP.Eye.Blinking;

/// <summary>
///     Handles custom eyelids that match the shape of eye markings.
/// </summary>
[Prototype]
public sealed partial class MarkingEyelidsPrototype : IPrototype
{
    [IdDataField]
    public string ID { get; private set; } = default!;

    /// <summary>
    ///     The eyelid RSI.
    /// </summary>
    [DataField(required: true)]
    public ResPath Sprite;

    /// <summary>
    ///     The eye markings that these eyelids are for.
    /// </summary>
    [DataField(required: true)]
    public List<ProtoId<MarkingPrototype>> Markings = new();
}
