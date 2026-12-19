using Content.Shared.Access;
using Content.Shared.Roles;
using Robust.Shared.Prototypes;

namespace Content.Shared._TP.Access;

/// <summary>
///     Shared-side class that groups access levels under a department, for our ID card console.
///     Access levels in no tab go under "Other".
/// </summary>
[Prototype]
public sealed partial class AccessDepartmentPrototype : IPrototype
{
    [IdDataField]
    public string ID { get; private set; } = default!;

    /// <summary>
    ///     The department tab which this is listed under.
    /// </summary>
    [DataField(required: true)]
    public ProtoId<DepartmentPrototype> Department;

    /// <summary>
    ///     The access levels shown under this department.
    /// </summary>
    [DataField]
    public List<ProtoId<AccessLevelPrototype>> AccessLevels = new();
}
