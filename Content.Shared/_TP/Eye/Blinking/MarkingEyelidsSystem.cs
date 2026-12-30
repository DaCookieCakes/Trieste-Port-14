using Content.Shared.Body;
using Content.Shared.Eye.Blinking;
using Content.Shared.Humanoid;
using Content.Shared.Humanoid.Markings;
using Robust.Shared.Prototypes;
using Robust.Shared.Utility;

namespace Content.Shared._TP.Eye.Blinking;

/// <summary>
///     Swaps an eye organ's blinking eyelids to match its eye marking, using <see cref="MarkingEyelidsPrototype"/>.
/// </summary>
public sealed partial class MarkingEyelidsSystem : EntitySystem
{
    [Dependency] private IPrototypeManager _proto = default!;
    [Dependency] private IComponentFactory _factory = default!;

    private static readonly HumanoidVisualLayers[] EyeLayers =
    [
        HumanoidVisualLayers.OverEyes,
        HumanoidVisualLayers.Eyes,
    ];

    private readonly Dictionary<ProtoId<MarkingPrototype>, ResPath> _eyelids = new();

    public override void Initialize()
    {
        base.Initialize();
        
        RebuildLookup();
    }

    [SubscribeLocalEvent]
    private void OnPrototypesReloaded(PrototypesReloadedEventArgs args)
    {
        if (args.WasModified<MarkingEyelidsPrototype>())
            RebuildLookup();
    }

    private void RebuildLookup()
    {
        _eyelids.Clear();
        foreach (var proto in _proto.EnumeratePrototypes<MarkingEyelidsPrototype>())
        {
            foreach (var marking in proto.Markings)
            {
                if (!_eyelids.TryAdd(marking, proto.Sprite))
                    Log.Warning($"Marking {marking} is listed in more than one markingEyelids; {proto.ID} is ignored for it.");
            }
        }
    }

    [SubscribeLocalEvent]
    private void OnApplyMarkings(Entity<EyeBlinkingComponent> ent, ref BodyRelayedEvent<ApplyOrganMarkingsEvent> args)
    {
        if (!TryComp<OrganComponent>(ent, out var organ) || organ.Category is not { } category)
            return;

        if (!args.Args.Markings.TryGetValue(category, out var newMarkings))
            return;

        // We read from the event, rather than VisualOrganMarkingsComponent.
        var current = CompOrNull<VisualOrganMarkingsComponent>(ent)?.Markings;

        var sprite = GetOrganEyelids(ent);
        foreach (var layer in EyeLayers)
        {
            if (!newMarkings.TryGetValue(layer, out var markings)
                && (current == null || !current.TryGetValue(layer, out markings)))
                continue;

            if (FindEyelids(markings) is { } found)
            {
                sprite = found;
                break;
            }
        }

        if (ent.Comp.EyelidsSprite == sprite)
            return;

        ent.Comp.EyelidsSprite = sprite;
        Dirty(ent);
    }

    private ResPath? FindEyelids(List<Marking> markings)
    {
        for (var i = markings.Count - 1; i >= 0; i--)
        {
            if (_eyelids.TryGetValue(markings[i].MarkingId, out var sprite))
                return sprite;
        }

        return null;
    }

    private ResPath? GetOrganEyelids(Entity<EyeBlinkingComponent> ent)
    {
        if (MetaData(ent).EntityPrototype is { } proto
            && proto.TryComp<EyeBlinkingComponent>(out var protoComp, _factory))
        {
            return protoComp.EyelidsSprite;
        }

        return ent.Comp.EyelidsSprite;
    }
}
